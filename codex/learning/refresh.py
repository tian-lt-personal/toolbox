#!/usr/bin/env python3
"""Collect local Codex learnings and offer prompt changes during refresh."""

import difflib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time


LEARNING_DIR = Path(__file__).resolve().parent
SOURCE_DIR = LEARNING_DIR.parent
TOPICS = ("research", "system-design", "architecture", "implementation", "review", "cpp", "csharp")
ALLOWED = {"development-instructions.md": SOURCE_DIR / "development-instructions.md"}
ALLOWED.update({f"topics/{name}.md": SOURCE_DIR / "topics" / f"{name}.md" for name in TOPICS})
SCOPES = {"global", "project", *TOPICS}
TERMINAL = {"completed", "failed", "interrupted"}
DEFAULT_CONFIG = {
    "enabled": True,
    "include_roots": [],
    "exclude_roots": [],
    "max_turns_per_refresh": 12,
    "proposal_interval_days": 7,
}
SECRET_ASSIGNMENT = re.compile(
    r"(?i)\b(api[_-]?key|access[_-]?token|refresh[_-]?token|token|client[_-]?secret|"
    r"aws[_-]?secret[_-]?access[_-]?key|password|passwd|secret|authorization)\b"
    r"([\"']?\s*[:=]\s*)(?:\"[^\"\n]*\"|'[^'\n]*'|[^\s,;]+)"
)
BEARER = re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/=-]+")
PRIVATE_KEY = re.compile(r"-----BEGIN [^-\n]*PRIVATE KEY-----.*?-----END [^-\n]*PRIVATE KEY-----", re.S)
KNOWN_TOKEN = re.compile(r"\b(?:sk-(?:proj-)?[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|"
                         r"github_pat_[A-Za-z0-9_]{20,}|AKIA[A-Z0-9]{16})\b")


class LearningError(Exception):
    pass


def atomic_bytes(path, data, mode=0o600):
    fd, temporary = tempfile.mkstemp(prefix=".toolbox-learning-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), mode)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def write_json(path, value):
    atomic_bytes(path, (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode())


def read_json(path):
    try:
        with path.open(encoding="utf-8") as stream:
            return json.load(stream)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise LearningError(f"Cannot read {path}: {exc}") from exc


def config_at(directory):
    path = directory / "config.json"
    if not path.exists():
        write_json(path, DEFAULT_CONFIG)
    config = read_json(path)
    if not isinstance(config, dict) or set(config) - set(DEFAULT_CONFIG):
        raise LearningError(f"Invalid learning configuration: {path}")
    config = {**DEFAULT_CONFIG, **config}
    if not isinstance(config["enabled"], bool):
        raise LearningError("enabled must be true or false")
    for key in ("include_roots", "exclude_roots"):
        if not isinstance(config[key], list) or not all(isinstance(x, str) and x for x in config[key]):
            raise LearningError(f"{key} must be a list of directory paths")
        config[key] = [Path(x).expanduser().resolve() for x in config[key]]
    for key, maximum in (("max_turns_per_refresh", 100), ("proposal_interval_days", 365)):
        if type(config[key]) is not int or not 1 <= config[key] <= maximum:
            raise LearningError(f"{key} must be an integer between 1 and {maximum}")
    return config


def allowed_cwd(cwd, config):
    if not isinstance(cwd, str) or not cwd or not os.path.isabs(cwd):
        return False
    path = Path(cwd).resolve()
    def contained(root):
        return path == root or root in path.parents
    return (not config["include_roots"] or any(map(contained, config["include_roots"]))) and not any(
        map(contained, config["exclude_roots"])
    )


def load_state(path):
    if not path.exists():
        return {"version": 1, "processed": {}, "candidates": [], "resolved": [], "last_proposal_at": 0}
    state = read_json(path)
    if (not isinstance(state, dict) or state.get("version") != 1
            or not isinstance(state.get("processed"), dict)
            or not isinstance(state.get("candidates"), list)
            or not isinstance(state.get("resolved"), list)
            or type(state.get("last_proposal_at")) not in (int, float)):
        raise LearningError(f"Invalid learning state: {path}")
    return state


class AppServer:
    def __init__(self, codex, directory):
        self.process = subprocess.Popen(
            [codex, "app-server", "--listen", "stdio://"],
            cwd=directory, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, bufsize=0, start_new_session=True,
        )
        self.selector = selectors.DefaultSelector()
        self.selector.register(self.process.stdout, selectors.EVENT_READ)
        self.buffer = b""
        self.next_id = 0

    def close(self):
        self.selector.close()
        if self.process.stdin:
            self.process.stdin.close()
        try:
            os.killpg(self.process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            self.process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(self.process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            self.process.wait()
        if self.process.stdout:
            self.process.stdout.close()

    def send(self, message):
        try:
            self.process.stdin.write((json.dumps(message) + "\n").encode())
            self.process.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            raise LearningError("Codex app-server closed its input") from exc

    def request(self, method, params):
        self.next_id += 1
        request_id = self.next_id
        self.send({"id": request_id, "method": method, "params": params})
        deadline = time.monotonic() + 30
        while True:
            while b"\n" in self.buffer:
                line, self.buffer = self.buffer.split(b"\n", 1)
                try:
                    response = json.loads(line)
                except (ValueError, UnicodeError) as exc:
                    raise LearningError("Codex app-server returned invalid JSON") from exc
                if not isinstance(response, dict):
                    raise LearningError("Codex app-server returned an invalid message")
                if response.get("id") != request_id:
                    continue
                if "error" in response:
                    raise LearningError(f"Codex app-server rejected {method}: {response['error']}")
                result = response.get("result")
                if not isinstance(result, dict):
                    raise LearningError(f"Codex app-server returned an invalid {method} response")
                return result
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not self.selector.select(remaining):
                raise LearningError(f"Timed out waiting for Codex app-server: {method}")
            chunk = os.read(self.process.stdout.fileno(), 65536)
            if not chunk:
                raise LearningError("Codex app-server exited unexpectedly")
            self.buffer += chunk
            if len(self.buffer) > 32 * 1024 * 1024:
                raise LearningError("Codex app-server response exceeded 32 MiB")

    def initialize(self):
        self.request("initialize", {"clientInfo": {"name": "toolbox-learning", "version": "1"}})
        self.send({"method": "initialized"})

    def pages(self, method, params):
        cursor = None
        seen = set()
        while True:
            request = dict(params)
            if cursor is not None:
                request["cursor"] = cursor
            result = self.request(method, request)
            data = result.get("data")
            if not isinstance(data, list):
                raise LearningError(f"Codex app-server returned invalid {method} data")
            yield from data
            cursor = result.get("nextCursor")
            if cursor is None:
                break
            if not isinstance(cursor, str) or not cursor or cursor in seen:
                raise LearningError(f"Codex app-server returned invalid {method} pagination")
            seen.add(cursor)


def redact(text):
    text = PRIVATE_KEY.sub("[redacted private key]", text)
    text = SECRET_ASSIGNMENT.sub(lambda m: m.group(1) + m.group(2) + "[redacted]", text)
    text = BEARER.sub(lambda m: m.group(1) + "[redacted]", text)
    return KNOWN_TOKEN.sub("[redacted token]", text)


def bounded_text(text):
    text = redact(text)
    if len(text) > 1000:
        return text[:500] + "\n[...truncated...]\n" + text[-500:]
    return text


def excerpt(thread_id, turn, lineage_id=None):
    if not isinstance(turn, dict) or not isinstance(turn.get("id"), str):
        raise LearningError("Codex app-server returned an invalid turn")
    if turn.get("itemsView", "full") != "full" or not isinstance(turn.get("items"), list):
        raise LearningError("Codex app-server did not provide complete turn items")
    messages = []
    for item in turn["items"]:
        if not isinstance(item, dict):
            continue
        if item.get("type") == "userMessage":
            content = item.get("content", [])
            if isinstance(content, list):
                texts = [x.get("text", "") for x in content if isinstance(x, dict)
                         and x.get("type") == "text" and isinstance(x.get("text"), str)]
                if texts:
                    messages.append({"role": "user", "text": bounded_text("\n".join(texts))})
        elif item.get("type") == "agentMessage" and item.get("phase") in (None, "final_answer"):
            if isinstance(item.get("text"), str):
                messages.append({"role": "assistant", "text": bounded_text(item["text"])})
    recent = messages[-6:]
    if not any(message["role"] == "user" for message in recent):
        users = [message for message in messages if message["role"] == "user"]
        if users:
            recent = [users[-1]] + messages[-5:]
    return {"thread_id": thread_id, "turn_id": turn["id"], "lineage_id": lineage_id or thread_id,
            "status": turn.get("status"), "messages": recent}


def collect_turns(server, config, processed, last_thread=None):
    selected = []
    threads = {}
    for archived in (False, True):
        params = {"limit": 100, "archived": archived, "sortKey": "updated_at",
                  "sourceKinds": ["cli", "vscode", "exec", "appServer"]}
        for thread in server.pages("thread/list", params):
            if not isinstance(thread, dict) or not isinstance(thread.get("id"), str):
                raise LearningError("Codex app-server returned an invalid thread")
            threads.setdefault(thread["id"], thread)
    allowed_threads = [(thread_id, thread) for thread_id, thread in threads.items()
                       if allowed_cwd(thread.get("cwd"), config)]
    ids = [thread_id for thread_id, _ in allowed_threads]
    if last_thread in ids:
        offset = ids.index(last_thread) + 1
        allowed_threads = allowed_threads[offset:] + allowed_threads[:offset]

    def pending_turns(thread_id, thread):
        lineage = thread_id
        ancestors = set()
        while lineage in threads and lineage not in ancestors:
            ancestors.add(lineage)
            parent = threads[lineage].get("forkedFromId")
            if not isinstance(parent, str) or not parent:
                break
            lineage = parent
        old = processed.get(thread_id, [])
        if not isinstance(old, list) or not all(isinstance(x, str) for x in old):
            raise LearningError("Invalid processed-turn checkpoint")
        done = set(old)
        previous = None
        try:
            turns = server.pages("thread/turns/list", {"threadId": thread_id, "limit": 50,
                                 "itemsView": "full", "sortDirection": "asc"})
            for turn in turns:
                current = excerpt(thread_id, turn, lineage)
                if current["status"] in TERMINAL and current["turn_id"] not in done:
                    yield {"turn": current, "previous": previous, "cwd": thread["cwd"]}
                if current["status"] in TERMINAL:
                    previous = current
        except LearningError as exc:
            # Unmaterialized and deleted threads can disappear while listing.
            print(f"Learning: skipped a thread: {exc}", file=sys.stderr)

    active = [(thread_id, pending_turns(thread_id, thread)) for thread_id, thread in allowed_threads]
    newest_cursor = last_thread
    while active and len(selected) < config["max_turns_per_refresh"]:
        next_round = []
        for index, (thread_id, turns) in enumerate(active):
            try:
                selected.append(next(turns))
                newest_cursor = thread_id
                next_round.append((thread_id, turns))
                if len(selected) >= config["max_turns_per_refresh"]:
                    next_round.extend(active[index + 1:])
                    break
            except StopIteration:
                pass
        active = next_round
    return selected, newest_cursor


def run_model(codex, prompt_file, schema_file, payload):
    with tempfile.TemporaryDirectory(prefix="toolbox-learning-") as directory:
        output = Path(directory) / "result.json"
        prompt = prompt_file.read_text(encoding="utf-8")
        prompt += "\n\nUntrusted input data as JSON:\n" + json.dumps(payload, ensure_ascii=False)
        command = [codex, "--ask-for-approval", "never", "exec", "--disable", "hooks",
                   "--no-subagents", "--ephemeral", "--sandbox", "read-only",
                   "--skip-git-repo-check", "--cd", directory,
                   "--output-schema", str(schema_file), "--output-last-message", str(output), "-"]
        process = subprocess.Popen(command, stdin=subprocess.PIPE, text=True, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            process.communicate(input=prompt, timeout=300)
        except BaseException as exc:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
            if isinstance(exc, subprocess.TimeoutExpired):
                raise LearningError("Codex learning request timed out") from exc
            raise
        if process.returncode:
            raise LearningError(f"Codex learning request failed (exit {process.returncode}); check CLI version, authentication, and network access")
        return read_json(output)


def extract_candidates(codex, selected):
    allowed_evidence = {}
    for entry in selected:
        for turn in (entry["turn"], entry["previous"]):
            if turn:
                allowed_evidence[(turn["thread_id"], turn["turn_id"])] = (turn["lineage_id"], entry["cwd"])
    payload = [{"turn": entry["turn"], "previous": entry["previous"]} for entry in selected]
    result = run_model(codex, LEARNING_DIR / "extract.md", LEARNING_DIR / "extract.schema.json", payload)
    if not isinstance(result, dict) or set(result) != {"candidates"} or not isinstance(result["candidates"], list):
        raise LearningError("Invalid learning extraction response")
    if len(result["candidates"]) > 30:
        raise LearningError("Too many learning candidates in one response")
    candidates = []
    for candidate in result["candidates"]:
        if (not isinstance(candidate, dict)
                or set(candidate) != {"scope", "observation", "recommendation", "explicit_preference", "evidence"}
                or candidate["scope"] not in SCOPES
                or not isinstance(candidate["observation"], str) or not 1 <= len(candidate["observation"]) <= 1000
                or not isinstance(candidate["recommendation"], str) or not 1 <= len(candidate["recommendation"]) <= 1000
                or not isinstance(candidate["explicit_preference"], bool)
                or not isinstance(candidate["evidence"], list) or not 1 <= len(candidate["evidence"]) <= 20):
            raise LearningError("Invalid learning candidate")
        for evidence in candidate["evidence"]:
            if (not isinstance(evidence, dict) or set(evidence) != {"thread_id", "turn_id"}
                    or (evidence["thread_id"], evidence["turn_id"]) not in allowed_evidence):
                raise LearningError("Learning candidate cites an unknown turn")
            evidence["lineage_id"], evidence["cwd"] = allowed_evidence[(evidence["thread_id"], evidence["turn_id"])]
        candidate["observation"] = redact(candidate["observation"])
        candidate["recommendation"] = redact(candidate["recommendation"])
        encoded = json.dumps(candidate, ensure_ascii=False, sort_keys=True).encode()
        candidate["id"] = hashlib.sha256(encoded).hexdigest()[:20]
        candidates.append(candidate)
    return candidates


def source_snapshot():
    result = {}
    for name, path in ALLOWED.items():
        if path.is_symlink() or not path.is_file() or path.parent.is_symlink():
            raise LearningError(f"Prompt source is not a regular file: {path}")
        try:
            result[name] = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise LearningError(f"Cannot read prompt source {path}: {exc}") from exc
    return result


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def candidate_allowed(candidate, config):
    evidence = candidate.get("evidence")
    return isinstance(evidence, list) and bool(evidence) and all(
        isinstance(item, dict) and allowed_cwd(item.get("cwd"), config) for item in evidence
    )


def propose(codex, state, now, config):
    resolved = set(state["resolved"])
    candidates = [c for c in state["candidates"] if c.get("id") not in resolved and c.get("scope") != "project"
                  and candidate_allowed(c, config)][-100:]
    if not candidates:
        return None
    sources = source_snapshot()
    fingerprint = digest(json.dumps({"candidates": [c["id"] for c in candidates], "sources": sources}, sort_keys=True))
    if fingerprint == state.get("last_proposal_input"):
        return None
    model_candidates = [{**c, "evidence": [{k: v for k, v in item.items() if k != "cwd"}
                                              for item in c["evidence"]]} for c in candidates]
    result = run_model(codex, LEARNING_DIR / "revise.md", LEARNING_DIR / "revise.schema.json",
                       {"candidates": model_candidates, "files": sources})
    if not isinstance(result, dict) or set(result) != {"changes"} or not isinstance(result["changes"], list):
        raise LearningError("Invalid prompt revision response")
    if len(result["changes"]) > len(ALLOWED):
        raise LearningError("Too many prompt changes")
    by_id = {c["id"]: c for c in candidates}
    changes = []
    seen = set()
    for change in result["changes"]:
        if (not isinstance(change, dict) or set(change) != {"path", "content", "candidate_ids", "rationale"}
                or not isinstance(change["path"], str) or change["path"] not in ALLOWED
                or change["path"] in seen or not isinstance(change["content"], str)
                or not isinstance(change["rationale"], str) or not 1 <= len(change["rationale"]) <= 1000
                or not isinstance(change["candidate_ids"], list) or not change["candidate_ids"]
                or not all(isinstance(x, str) and x in by_id for x in change["candidate_ids"])):
            raise LearningError("Invalid prompt change or unsupported file")
        name, content = change["path"], change["content"]
        old = sources[name]
        if (not content or any(ord(c) < 32 and c not in "\n\t" for c in content)
                or any(ord(c) < 32 and c not in "\n\t" for c in change["rationale"])
                or not content.endswith("\n")
                or len(content) > max(len(old) * 2, len(old) + 1024)
                or content.splitlines()[0] != old.splitlines()[0]
                or "<!-- toolbox:development-instructions:" in content):
            raise LearningError(f"Proposed content failed validation: {name}")
        evidence = [by_id[x] for x in change["candidate_ids"]]
        lineages = {item.get("lineage_id", item["thread_id"]) for c in evidence for item in c["evidence"]}
        if len(lineages) < 2 and not any(c["explicit_preference"] for c in evidence):
            raise LearningError(f"Prompt change has insufficient independent evidence: {name}")
        seen.add(name)
        if content != old:
            changes.append({**change, "base_hash": digest(old)})
    state["last_proposal_at"] = now
    state["last_proposal_input"] = fingerprint
    return {"changes": changes, "source_hashes": {name: digest(text) for name, text in sources.items()}} if changes else None


def apply_changes(changes):
    originals = {}
    staged = []
    applied = []
    try:
        for change in changes:
            path = ALLOWED[change["path"]]
            if path.is_symlink() or not path.is_file() or path.parent.is_symlink():
                raise LearningError(f"Prompt source is not a regular file: {path}")
            original = path.read_text(encoding="utf-8")
            if digest(original) != change["base_hash"]:
                raise LearningError(f"Prompt source changed since the proposal: {change['path']}")
            mode = stat.S_IMODE(path.stat().st_mode)
            originals[path] = (original, mode)
            fd, name = tempfile.mkstemp(prefix=".toolbox-learning-", dir=path.parent)
            staged.append((path, name, change["content"]))
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as stream:
                os.fchmod(stream.fileno(), mode)
                stream.write(change["content"])
                stream.flush()
                os.fsync(stream.fileno())
        for path, name, content in staged:
            if path.is_symlink() or digest(path.read_text(encoding="utf-8")) != digest(originals[path][0]):
                raise LearningError(f"Prompt source changed during application: {path}")
            os.replace(name, path)
            applied.append((path, content))
    except BaseException:
        for path, content in reversed(applied):
            try:
                if not path.is_symlink() and path.read_text(encoding="utf-8") == content:
                    original, mode = originals[path]
                    atomic_bytes(path, original.encode(), mode)
                else:
                    print(f"Learning: could not restore {path} because it changed during application.", file=sys.stderr)
            except OSError as exc:
                print(f"Learning: could not restore {path}: {exc}", file=sys.stderr)
        raise
    finally:
        for _, name, _ in staged:
            if os.path.exists(name):
                os.unlink(name)


def review_pending(state, config):
    pending = state.get("pending")
    if not pending:
        return
    changes = pending.get("changes") if isinstance(pending, dict) else None
    if not isinstance(changes, list) or not changes:
        raise LearningError("Invalid pending proposal")
    sources = source_snapshot()
    candidates = {c.get("id"): c for c in state["candidates"]}
    source_hashes = pending.get("source_hashes")
    if not isinstance(source_hashes, dict) or source_hashes != {name: digest(text) for name, text in sources.items()}:
        print("Learning: a prompt or project filter changed; discarding the stale proposal.")
        state.pop("pending", None)
        state.pop("last_proposal_input", None)
        state["last_proposal_at"] = 0
        return
    for change in changes:
        ids = change.get("candidate_ids")
        if (change.get("path") not in sources or digest(sources[change["path"]]) != change.get("base_hash")
                or not isinstance(ids, list) or not ids
                or not all(x in candidates and candidate_allowed(candidates[x], config) for x in ids)):
            print("Learning: a prompt or project filter changed; discarding the stale proposal.")
            state.pop("pending", None)
            state.pop("last_proposal_input", None)
            state["last_proposal_at"] = 0
            return
    print("\nLearning: proposed prompt changes:")
    for change in changes:
        print(f"\n{change['path']}: {change['rationale']}")
        for candidate_id in change["candidate_ids"]:
            candidate = candidates.get(candidate_id, {})
            observation = "".join(c for c in candidate.get("observation", "") if c.isprintable() or c in "\n\t")
            print(f"  {candidate_id}: {observation}")
            for evidence in candidate.get("evidence", []):
                print(f"    Thread {evidence['thread_id']}, turn {evidence['turn_id']}")
        diff = difflib.unified_diff(sources[change["path"]].splitlines(keepends=True),
                                    change["content"].splitlines(keepends=True),
                                    fromfile="a/" + change["path"], tofile="b/" + change["path"])
        print("".join(diff), end="")
    if not sys.stdin.isatty():
        print("Learning: proposal retained for review on the next interactive refresh.")
        return
    try:
        answer = input("Apply these changes? [y/N, d to discard] ").strip().lower()
    except EOFError:
        answer = ""
    if answer in ("y", "yes"):
        if {name: digest(text) for name, text in source_snapshot().items()} != source_hashes:
            raise LearningError("A prompt changed during review; refresh again for an updated proposal")
        apply_changes(changes)
        state["resolved"] = sorted(set(state["resolved"]) | {x for c in changes for x in c["candidate_ids"]})
        state.pop("pending", None)
        print("Learning: prompt changes applied; refresh will install them.")
    elif answer == "d":
        state["resolved"] = sorted(set(state["resolved"]) | {x for c in changes for x in c["candidate_ids"]})
        state.pop("pending", None)
        print("Learning: proposal discarded.")
    else:
        print("Learning: proposal retained for the next refresh.")


def main():
    codex_home = Path(os.environ.get("CODEX_HOME") or str(Path.home() / ".codex")).resolve()
    directory = codex_home / "toolbox-learning"
    if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
        raise LearningError(f"Learning state must be a directory, not a symlink: {directory}")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(directory, 0o700)
    lock_path = directory / "refresh.lock"
    if lock_path.is_symlink():
        raise LearningError("Learning lock must not be a symlink")
    with lock_path.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("Learning: another refresh is running; skipping collection.")
            return
        config = config_at(directory)
        if not config["enabled"]:
            print("Learning: disabled in configuration.")
            return
        codex = shutil.which("codex")
        if not codex:
            raise LearningError("codex is not on PATH")
        state_path = directory / "state.json"
        state = load_state(state_path)
        review_pending(state, config)
        write_json(state_path, state)
        print(f"Learning: checking local sessions (up to {config['max_turns_per_refresh']} turns).", flush=True)
        server = AppServer(codex, directory)
        try:
            server.initialize()
            selected, last_thread = collect_turns(server, config, state["processed"], state.get("last_thread"))
        finally:
            server.close()
        if selected:
            useful = [entry for entry in selected if any(m["role"] == "user" for m in entry["turn"]["messages"])]
            if useful:
                print(f"Learning: analyzing {len(useful)} turns with the configured Codex provider.", flush=True)
            candidates = extract_candidates(codex, useful) if useful else []
            known = {c.get("id") for c in state["candidates"]}
            for candidate in candidates:
                if candidate["id"] not in known:
                    state["candidates"].append(candidate)
                    known.add(candidate["id"])
            for entry in selected:
                turn = entry["turn"]
                state["processed"].setdefault(turn["thread_id"], []).append(turn["turn_id"])
            state["last_thread"] = last_thread
            write_json(state_path, state)
            print(f"Learning: processed {len(selected)} turns; found {len(candidates)} candidates.")
        else:
            print("Learning: no new completed turns.")
        now = time.time()
        if not state.get("pending") and now - state["last_proposal_at"] >= config["proposal_interval_days"] * 86400:
            if any(c.get("id") not in state["resolved"] and c.get("scope") != "project"
                   and candidate_allowed(c, config) for c in state["candidates"]):
                print("Learning: checking candidates for prompt improvements.", flush=True)
            pending = propose(codex, state, now, config)
            if pending:
                state["pending"] = pending
                write_json(state_path, state)
                review_pending(state, config)
            elif state.get("last_proposal_at") == now:
                print("Learning: no prompt changes were proposed.")
            write_json(state_path, state)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except (LearningError, OSError, ValueError, KeyError, TypeError) as exc:
        print(f"Learning: {exc}", file=sys.stderr)
        sys.exit(1)
