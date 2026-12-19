# Modern C++

- Match the project's configured C++ standard, compiler support, and style; use
  newer features only when supported. Prefer standard library facilities, RAII,
  explicit ownership, value semantics, and const correctness where appropriate.
- Guard against undefined behavior, dangling references, data races, integer
  errors, and exception-safety problems. Treat raw pointers as non-owning unless
  the interface explicitly says otherwise; use smart pointers when ownership is
  shared or transferred and a value is unsuitable.
- Respect existing API and ABI constraints. Measure performance-sensitive
  changes instead of relying on assumptions, and use available compiler
  warnings or sanitizers when appropriate.
