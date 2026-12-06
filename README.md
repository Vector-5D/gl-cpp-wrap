# gl-cpp-wrap

A Python code generator that reads C headers for OpenGL-related libraries (currently **GLAD** and **GLFW**) and outputs thin, header-only, `snake_case` **C++17** wrappers.

## Features

- **Idiomatic `snake_case` naming:** Converts `CamelCase` functions and `UPPER_SNAKE_CASE` constants into `snake_case` functions, `k_`-prefixed `inline constexpr` constants, and snake_case type aliases inside dedicated namespaces (`gl::`, `glfw::`).
- **Type-safe `enum class` mappings:** Automatically maps key/button/action constants in GLFW into strongly typed `enum class` types (`glfw::key`, `glfw::action`, `glfw::mouse_button`) and supports custom enum configurations via JSON.
- **Debug OpenGL error checking:** Optionally emits a `GL_CHECK()` call after every wrapped OpenGL function in debug builds (`#ifndef NDEBUG`), printing human-readable `glGetError()` names to `std::cerr`.
- **Optional `[[nodiscard]]` attributes:** Marks value-returning wrappers `[[nodiscard]]` when `--nodiscard` is passed.
- **Automatic formatting:** Formats generated headers using `clang-format` if available on `PATH` (or with a custom style file).

## Example Output

Given standard GLAD and GLFW headers, `gen_wrappers.py` turns C-style calls:

```cpp
glfwWindowHint(GLFW_CONTEXT_VERSION_MAJOR, 3);
GLFWwindow* win = glfwCreateWindow(800, 600, "Demo", nullptr, nullptr);
if (glfwGetKey(win, GLFW_KEY_ESCAPE) == GLFW_PRESS) {
    glfwSetWindowShouldClose(win, GLFW_TRUE);
}
glClearColor(0.1f, 0.1f, 0.15f, 1.0f);
glClear(GL_COLOR_BUFFER_BIT);
```

into thin C++17 wrappers:

```cpp
#include <wrap/glfw/glfw.h>
#include <wrap/gl/gl.h>

glfw::window_hint(glfw::k_context_version_major, 3);
glfw::window* win = glfw::create_window(800, 600, "Demo", nullptr, nullptr);
if (glfw::get_key(win, glfw::key::escape) == glfw::action::press) {
    glfw::set_window_should_close(win, glfw::k_true);
}
gl::clear_color(0.1f, 0.1f, 0.15f, 1.0f);
gl::clear(gl::k_color_buffer_bit);
```

## Requirements

- **Python 3.10+** (no third-party Python packages required)
- **C++17** compiler for the generated headers (`inline constexpr`)
- **`clang-format`** _(optional)_ — used automatically to format generated files unless `--no-format` is passed

## Generated File Layout

Running the generator creates one subdirectory per enabled library inside `--out-dir`:

```text
<out-dir>/
├── gl/
│   ├── gl.h             # Umbrella header
│   ├── gl-types.h       # Type aliases (gl::uint_t, gl::enum_t, ...) and enum classes
│   ├── gl-constants.h   # inline constexpr constants (gl::k_color_buffer_bit, ...)
│   ├── gl-functions.h   # Inline function wrappers
│   └── gl-check.h       # Debug-only glGetError() helper (unless --no-check)
└── glfw/
    ├── glfw.h           # Umbrella header
    ├── glfw-types.h     # Type aliases (glfw::window, ...) and enum classes
    ├── glfw-constants.h # inline constexpr constants (glfw::k_context_version_major, ...)
    └── glfw-functions.h # Inline function wrappers
```

## Usage

### Basic Usage

Generate wrappers for both GLAD and GLFW into `include/wrap`:

```bash
python3 gen_wrappers.py \
  --glad path/to/glad/gl.h \
  --glfw path/to/GLFW/glfw3.h \
  --out-dir include/wrap \
  --include-prefix wrap \
  --glad-include '<glad/gl.h>' \
  --glfw-include '<GLFW/glfw3.h>'
```

On Linux/Unix systems where GLFW is installed globally, `--glfw` can be passed without an argument to default to `/usr/include/GLFW/glfw3.h`:

```bash
python3 gen_wrappers.py --glad path/to/glad/gl.h --glfw --out-dir generated
```

### CLI Options

| Flag                      | Default                              | Description                                                                            |
| :------------------------ | :----------------------------------- | :------------------------------------------------------------------------------------- |
| `--glad HEADER`           | —                                    | Path to the GLAD C header (`glad/gl.h` or `glad/glad.h`).                              |
| `--glfw [HEADER]`         | `/usr/include/GLFW/glfw3.h`          | Path to `glfw3.h`. Omit the value to use the system header path.                       |
| `--out-dir DIR`           | `.`                                  | Output root directory where library subdirectories are created.                        |
| `--include-prefix PREFIX` | Derived from `--out-dir`             | Prefix used in internal `#include <prefix/gl/...>` directives.                         |
| `--gl-namespace NS`       | `gl`                                 | C++ namespace and output directory name for OpenGL.                                    |
| `--glfw-namespace NS`     | `glfw`                               | C++ namespace and output directory name for GLFW.                                      |
| `--glad-include INC`      | Derived from `--glad`                | `#include` directive emitted for GLAD (e.g. `'<glad/gl.h>'`).                          |
| `--glfw-include INC`      | Derived from `--glfw`                | `#include` directive emitted for GLFW (e.g. `'<GLFW/glfw3.h>'`).                       |
| `--ext EXT`               | `.h`                                 | File extension for generated headers (e.g. `.hpp`).                                    |
| `--spdx ID`               | `MIT`                                | `SPDX-License-Identifier` header comment; pass `''` to omit.                           |
| `--gl-check-macro NAME`   | `GL_CHECK`                           | Macro invoked after each OpenGL call in debug builds.                                  |
| `--no-check`              | `false`                              | Disable generation and insertion of `GL_CHECK` calls.                                  |
| `--enums-file FILE`       | —                                    | Path to a JSON file defining additional `enum class` mappings.                         |
| `--no-split-suffix`       | `false`                              | Keep OpenGL vector/type suffixes attached (`get_shaderiv` instead of `get_shader_iv`). |
| `--nodiscard`             | `false`                              | Add `[[nodiscard]]` to all value-returning wrapper functions.                          |
| `--no-constants`          | `false`                              | Skip generating `*-constants.h` files.                                                 |
| `--no-format`             | `false`                              | Skip running `clang-format` on generated files.                                        |
| `--style-file FILE`       | `./_clang-format` or `.clang-format` | Explicit `clang-format` configuration file.                                            |

### Custom Enum Classes (`--enums-file`)

You can group C constants into strongly typed `enum class` definitions and bind them to function parameters and return values using a JSON file:

```json
{
  "gl": {
    "enums": {
      "buffer_target": {
        "type": "GLenum",
        "prefix": "GL_",
        "members": ["GL_ARRAY_BUFFER", "GL_ELEMENT_ARRAY_BUFFER", "GL_UNIFORM_BUFFER"]
      },
      "shader_type": {
        "type": "GLenum",
        "prefix": "GL_",
        "members": ["GL_VERTEX_SHADER", "GL_FRAGMENT_SHADER"]
      }
    },
    "params": {
      "glBindBuffer.target": "buffer_target",
      "glCreateShader.type": "shader_type"
    },
    "returns": {}
  }
}
```

Pass the file via `--enums-file enums.json`. Any constant promoted into an `enum class` is automatically excluded from the plain `k_*` constants header to avoid duplication.

## Limitations

- **Regex-based parsing:** The parser targets standard GLAD and GLFW C header layouts rather than a full C preprocessor/AST (`libclang`), so heavily customized or preprocessed headers may require adjustments.
- **Vulkan functions in GLFW:** GLFW declarations referencing Vulkan types (`VkInstance`, `PFN_vkGetInstanceProcAddr`, etc.) are automatically skipped.

## Note

This project (including the generator script and documentation) was created functionally entirely by AI.
