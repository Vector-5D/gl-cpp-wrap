#!/usr/bin/env python3
"""Generate thin snake_case C++ wrappers around glad (OpenGL) and GLFW.

Reads the C headers (glad's gl.h / glad.h and GLFW's glfw3.h) and writes
header-only wrappers, one directory and namespace per library:

    <out-dir>/gl/gl.h                 OpenGL umbrella header
    <out-dir>/gl/gl-types.h           Type aliases and enum classes
    <out-dir>/gl/gl-constants.h       OpenGL constants
    <out-dir>/gl/gl-functions.h       OpenGL function wrappers
    <out-dir>/gl/gl-check.h           Debug-only OpenGL error checking

    <out-dir>/glfw/glfw.h             GLFW umbrella header
    <out-dir>/glfw/glfw-types.h       Type aliases and enum classes
    <out-dir>/glfw/glfw-constants.h   GLFW constants
    <out-dir>/glfw/glfw-functions.h   GLFW function wrappers

    <out-dir>/ft/ft.h                 FreeType umbrella header
    <out-dir>/ft/ft-types.h           Type aliases and enum classes (from C typedef enums)
    <out-dir>/ft/ft-constants.h       FreeType constants
    <out-dir>/ft/ft-functions.h       FreeType function wrappers

Requires C++17 for the generated code (inline constexpr).
"""

from __future__ import annotations

import warnings

warnings.filterwarnings("ignore")

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

LINE_LIMIT = 100
INDENT = " " * 4
SYSTEM_GLFW_HEADER = "/usr/include/GLFW/glfw3.h"
SYSTEM_FT_HEADERS = [
    f"/usr/include/freetype2/freetype/{name}" for name in ("freetype.h", "fttypes.h", "ftimage.h")
]

# Member names for C enumerators whose lowercase name is a C++ keyword. A trailing underscore
# (`default_`) would fail a lower_case enum-constant naming check, so pick a real word instead.
C_ENUM_MEMBER_RENAMES = {"FT_KERNING_DEFAULT": "standard"}

# Applied before snake_casing so "FreeType" -> freetype and "UInt32" -> uint32.
WORD_FIXES = {"FreeType": "Freetype", "UInt": "Uint", "ULong": "Ulong", "UShort": "Ushort"}
CONSTANT_PREFIX = "k_"

CPP_KEYWORDS = frozenset(
    """
    alignas alignof and and_eq asm auto bitand bitor bool break case catch char char8_t
    char16_t char32_t class compl concept const const_cast consteval constexpr constinit
    continue co_await co_return co_yield decltype default delete do double dynamic_cast else
    enum explicit export extern false float for friend goto if inline int long mutable
    namespace new noexcept not not_eq nullptr operator or or_eq private protected public
    register reinterpret_cast requires return short signed sizeof static static_assert
    static_cast struct switch template this thread_local throw true try typedef typeid
    typename union unsigned using virtual void volatile wchar_t while xor xor_eq
    """.split()
)

TYPE_WORDS = frozenset(
    {
        "void",
        "int",
        "char",
        "short",
        "long",
        "float",
        "double",
        "unsigned",
        "signed",
        "const",
        "volatile",
        "bool",
    }
)

GL_SCALAR_TYPES = (
    "GLenum GLboolean GLbitfield GLbyte GLshort GLint GLsizei GLubyte GLushort GLuint "
    "GLfloat GLdouble GLchar GLhalf GLfixed GLint64 GLuint64 GLsizeiptr GLintptr GLsync"
).split()

GL_TYPE_ALIASES = {t: t[2:].lower() + "_t" for t in GL_SCALAR_TYPES}

GLFW_TYPE_NAMES = {
    "GLFWglproc": "glproc",
    "GLFWvkproc": "vkproc",
    "GLFWmonitor": "monitor",
    "GLFWwindow": "window",
    "GLFWcursor": "cursor",
    "GLFWvidmode": "video_mode",
    "GLFWgammaramp": "gamma_ramp",
    "GLFWimage": "image",
    "GLFWgamepadstate": "gamepad_state",
    "GLFWallocator": "allocator",
    "GLFWallocatefun": "allocate_fun",
    "GLFWreallocatefun": "reallocate_fun",
    "GLFWdeallocatefun": "deallocate_fun",
    "GLFWerrorfun": "error_fun",
    "GLFWwindowposfun": "window_pos_fun",
    "GLFWwindowsizefun": "window_size_fun",
    "GLFWwindowclosefun": "window_close_fun",
    "GLFWwindowrefreshfun": "window_refresh_fun",
    "GLFWwindowfocusfun": "window_focus_fun",
    "GLFWwindowiconifyfun": "window_iconify_fun",
    "GLFWwindowmaximizefun": "window_maximize_fun",
    "GLFWframebuffersizefun": "framebuffer_size_fun",
    "GLFWwindowcontentscalefun": "window_content_scale_fun",
    "GLFWmousebuttonfun": "mouse_button_fun",
    "GLFWcursorposfun": "cursor_pos_fun",
    "GLFWcursorenterfun": "cursor_enter_fun",
    "GLFWscrollfun": "scroll_fun",
    "GLFWkeyfun": "key_fun",
    "GLFWcharfun": "char_fun",
    "GLFWcharmodsfun": "char_mods_fun",
    "GLFWdropfun": "drop_fun",
    "GLFWmonitorfun": "monitor_fun",
    "GLFWjoystickfun": "joystick_fun",
}

DEFAULT_ENUMS: dict[str, dict] = {
    "glfw": {
        "enums": {
            "key": {
                "type": "int",
                "prefix": "GLFW_KEY_",
                "match": r"GLFW_KEY_(?!LAST$).+",
                "rename": {"DELETE": "del"},
                "digit_prefix": "digit_",
            },
            "action": {
                "type": "int",
                "prefix": "GLFW_",
                "members": ["GLFW_RELEASE", "GLFW_PRESS", "GLFW_REPEAT"],
            },
            "mouse_button": {
                "type": "int",
                "prefix": "GLFW_MOUSE_BUTTON_",
                "match": r"GLFW_MOUSE_BUTTON_(?!LAST$).+",
                "digit_prefix": "button_",
            },
        },
        "params": {
            "glfwGetKey.key": "key",
            "glfwGetMouseButton.button": "mouse_button",
        },
        "returns": {
            "glfwGetKey": "action",
            "glfwGetMouseButton": "action",
        },
    },
    "gl": {
        "enums": {},
        "params": {},
        "returns": {},
    },
    # FreeType's own C enums become enum classes automatically; this maps the one function
    # that declares its enum parameter as a plain FT_UInt.
    "ft": {
        "enums": {},
        "params": {"FT_Get_Kerning.kern_mode": "kerning_mode"},
        "returns": {},
    },
}


# --------------------------------------------------------------------------------------
# Data model
# --------------------------------------------------------------------------------------


@dataclass
class Param:
    type: str
    name: str
    array: str = ""
    orig: str = ""
    enum: str | None = None
    enum_base: str = ""


@dataclass
class Function:
    c_name: str
    cpp_name: str
    ret: str
    params: list[Param]
    check: bool = False
    ret_enum: str | None = None
    ret_enum_base: str = ""


@dataclass
class Constant:
    c_name: str
    cpp_name: str
    cpp_type: str


@dataclass
class EnumClass:
    name: str
    base: str  # underlying type of the enum class
    members: list[tuple[str, str]]
    c_type: str = ""  # C enum typedef this mirrors (cast target); empty for config enums


@dataclass
class Library:
    functions: list[Function]
    constants: list[Constant]
    type_aliases: list[tuple[str, str]]
    enums: list[EnumClass] = field(default_factory=list)
    signature_aliases: dict[str, str] = field(default_factory=dict)


# --------------------------------------------------------------------------------------
# Naming
# --------------------------------------------------------------------------------------


def to_snake(identifier: str) -> str:
    """CamelCase / mixedCase -> snake_case."""
    s = identifier
    for word, fixed in WORD_FIXES.items():
        s = s.replace(word, fixed)
    s = re.sub(r"(\d)D(?![a-z])", r"\1d", s)
    s = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", s)
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s)
    return s.lower()


TYPE_SUFFIX = re.compile(r"(?P<stem>[a-z]{3,}?)(?P<suffix>(?:ui64|i64|ui|[ifd])?v)")


def split_type_suffix(snake: str) -> str:
    head, sep, last = snake.rpartition("_")
    m = TYPE_SUFFIX.fullmatch(last)
    return f"{head}{sep}{m['stem']}_{m['suffix']}" if m else snake


def safe_identifier(name: str) -> str:
    if name in CPP_KEYWORDS:
        return name + "_"
    if name[0].isdigit():
        return "_" + name
    return name


def function_name(c_name: str, prefix: str, split_suffix: bool = False) -> str:
    snake = to_snake(c_name[len(prefix) :])
    return safe_identifier(split_type_suffix(snake) if split_suffix else snake)


# --------------------------------------------------------------------------------------
# Text helpers
# --------------------------------------------------------------------------------------


def strip_comments(text: str) -> str:
    text = text.replace("\\\n", " ")
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    return re.sub(r"//[^\n]*", "", text)


def normalize_type(t: str) -> str:
    t = re.sub(r"\s+", " ", t).strip()
    t = re.sub(r"\s*\*\s*", "*", t)
    return re.sub(r"\*(?=[A-Za-z_])", "* ", t)


def alias_type(t: str, aliases: dict[str, str]) -> str:
    if not aliases:
        return t
    return re.sub(
        r"\bGL[A-Za-z0-9]+\b",
        lambda m: aliases.get(m.group(0), m.group(0)),
        t,
    )


def parse_params(raw: str) -> list[Param] | None:
    raw = " ".join(raw.split())

    if raw in ("", "void"):
        return []

    params: list[Param] = []
    used: set[str] = set()

    for index, piece in enumerate(raw.split(",")):
        piece = piece.strip()

        if "(" in piece or piece == "...":
            return None

        m = re.fullmatch(
            r"(?P<type>.*?)\b(?P<name>[A-Za-z_]\w*)\s*"
            r"(?P<array>(?:\[[^\]]*\])*)",
            piece,
        )

        orig = ""

        if m is None:
            type_, array = normalize_type(piece), ""
        else:
            type_part = m.group("type").strip()
            name = m.group("name")

            unnamed = (
                not type_part
                or name in TYPE_WORDS
                or re.match(r"(GL|GLFW|GLAD|Vk)", name)
            )

            if unnamed:
                type_, array = normalize_type(piece), ""
            else:
                type_ = normalize_type(type_part)
                array = m.group("array")
                orig = name

        if orig:
            name = safe_identifier(to_snake(orig))
        else:
            name = "loader" if re.search(r"GLADload", type_) else f"arg{index}"

        while name in used:
            name += "_"

        used.add(name)
        params.append(Param(type_, name, array, orig))

    return params


# --------------------------------------------------------------------------------------
# Constants
# --------------------------------------------------------------------------------------

INT_LITERAL = re.compile(
    r"(?P<sign>[-+]?)\s*(?P<num>0[xX][0-9a-fA-F]+|\d+)"
    r"(?P<suffix>[uUlL]*)"
)

IDENTIFIER = re.compile(r"[A-Za-z_]\w*")


def parse_int_literal(value: str) -> tuple[int, str] | None:
    value = value.strip()

    while value.startswith("(") and value.endswith(")"):
        value = value[1:-1].strip()

    m = INT_LITERAL.fullmatch(value)

    if m is None:
        return None

    num = m.group("num")
    number = int(num, 16) if num.lower().startswith("0x") else int(num)

    if m.group("sign") == "-":
        number = -number

    return number, m.group("suffix").lower()


def gl_constant_type(c_name: str, number: int, suffix: str) -> str:
    if c_name in ("GL_TRUE", "GL_FALSE"):
        return "GLboolean"

    if "ll" in suffix:
        return "GLuint64" if "u" in suffix else "GLint64"

    if number < 0:
        return "GLint"

    return "GLenum" if number <= 0xFFFFFFFF else "GLuint64"


def glfw_constant_type(c_name: str, number: int, suffix: str) -> str:
    if -0x80000000 <= number <= 0x7FFFFFFF:
        return "int"

    return "unsigned int" if 0 <= number <= 0xFFFFFFFF else "auto"


EXPR_TOKEN = re.compile(
    r"\s*(?:[A-Za-z_]\w*|0[xX][0-9a-fA-F]+[uUlL]*|\d+[uUlL]*|<<|>>|[|&~+\-()])"
)


def parse_const_expression(value: str) -> list[str] | None:
    """Identifiers used by a simple constant expression such as `( 1L << 3 )`; else None."""
    value = value.strip()
    if not value or value.count("(") != value.count(")") or not re.search(r"\w", value):
        return None

    pos, identifiers = 0, []

    while pos < len(value):
        m = EXPR_TOKEN.match(value, pos)

        if m is None:
            return None

        token = m.group().strip()

        if IDENTIFIER.fullmatch(token):
            identifiers.append(token)

        pos = m.end()

    return identifiers


def collect_constants(
    text: str,
    prefix: str,
    type_for,
    extra_known: frozenset[str] | set[str] = frozenset(),
) -> list[Constant]:
    """Collect `#define PREFIX_NAME <value>` as typed constants.

    A value may be an integer literal, another constant, or a simple expression over
    constants (`( 1L << 3 )`). `extra_known` lists further names an expression may use, such as
    function-like macros and C enumerators; the generated constant refers to the macro by name,
    so the compiler does the evaluation.
    """
    define = re.compile(
        rf"^[ \t]*#[ \t]*define[ \t]+"
        rf"(?P<name>{prefix}[A-Z0-9_]+)[ \t]+"
        rf"(?P<value>[^\n]+?)[ \t]*$",
        re.M,
    )

    version_flag = re.compile(rf"{prefix}(?:ES_|SC_)?VERSION_\d+_\d+")

    numeric: dict[str, str] = {}
    aliases: dict[str, str] = {}
    order: list[str] = []

    def resolve(name: str) -> str | None:
        seen: set[str] = set()

        while name in aliases and name not in seen:
            seen.add(name)
            name = aliases[name]

        return numeric.get(name)

    for m in define.finditer(text):
        name, value = m.group("name"), m.group("value")

        if name in numeric or name in aliases or version_flag.fullmatch(name):
            continue

        literal = parse_int_literal(value)

        if literal is not None:
            numeric[name] = type_for(name, *literal)
            order.append(name)
            continue

        if IDENTIFIER.fullmatch(value.strip()):
            aliases[name] = value.strip()
            order.append(name)
            continue

        identifiers = parse_const_expression(value)

        if identifiers is not None and all(
            resolve(i) is not None or i in extra_known for i in identifiers
        ):
            numeric[name] = "auto"
            order.append(name)

    constants = []

    for name in order:
        cpp_type = numeric.get(name) or resolve(name)

        if cpp_type is None:
            continue

        cpp_name = CONSTANT_PREFIX + name[len(prefix) :].lower()
        constants.append(Constant(name, cpp_name, cpp_type))

    return constants


# --------------------------------------------------------------------------------------
# glad
# --------------------------------------------------------------------------------------

PFN_TYPEDEF = re.compile(
    r"typedef\s+(?P<ret>[^;()]+?)\s*\(\s*(?:\w+\s*)?\*?\s*"
    r"(?P<pfn>PFN\w+PROC)\s*\)\s*"
    r"\((?P<params>[^;]*?)\)\s*;"
)

PFN_VARIABLE = re.compile(r"\b(?P<pfn>PFN\w+PROC)\s+glad_(?!debug_)(?P<name>gl\w+)\s*;")

GLAD_LOADER = re.compile(
    r"\b(?P<ret>int|void)\s+"
    r"(?P<name>glad(?:Loader)?(?:Load|Unload)\w*)\s*"
    r"\((?P<params>[^;{}]*?)\)\s*;"
)

GLAD_LOADER_NAME = re.compile(
    r"glad(?:Loader)?(?P<action>Load|Unload)"
    r"(?P<api>GLES1|GLES2|GLSC2|GL)?(?:Loader|UserPtr)?"
)

NO_CHECK = frozenset({"glGetError"})


def glad_loader_cpp_name(c_name: str) -> str:
    m = GLAD_LOADER_NAME.fullmatch(c_name)

    if m is None:
        return safe_identifier(to_snake(c_name.removeprefix("glad")))

    api = m.group("api")
    suffix = "" if api in (None, "GL") else "_" + api.lower()

    return m.group("action").lower() + suffix


def parse_glad(text: str, split_suffix: bool, check: bool) -> Library:
    text = strip_comments(text)
    functions: list[Function] = []

    prototypes: dict[str, tuple[str, list[Param]]] = {}

    for m in PFN_TYPEDEF.finditer(text):
        params = parse_params(m.group("params"))

        if params is None:
            print(
                f"warning: skipping {m.group('pfn')} (unsupported parameter list)",
                file=sys.stderr,
            )
            continue

        prototypes[m.group("pfn")] = (
            normalize_type(m.group("ret")),
            params,
        )

    # Loader entry points.
    for m in GLAD_LOADER.finditer(text):
        params = parse_params(m.group("params"))

        if params is not None:
            functions.append(
                Function(
                    m.group("name"),
                    glad_loader_cpp_name(m.group("name")),
                    m.group("ret"),
                    params,
                )
            )

    # GL entry points.
    for m in PFN_VARIABLE.finditer(text):
        proto = prototypes.get(m.group("pfn"))
        c_name = m.group("name")

        if proto is None or not re.match(r"gl[A-Z]", c_name):
            continue

        functions.append(
            Function(
                c_name,
                function_name(c_name, "gl", split_suffix),
                proto[0],
                proto[1],
                check=check and c_name not in NO_CHECK,
            )
        )

    present = [t for t in GL_SCALAR_TYPES if re.search(rf"typedef[^;]*\b{t}\s*;", text)]

    aliases = {t: GL_TYPE_ALIASES[t] for t in present}

    return Library(
        functions,
        collect_constants(text, "GL_", gl_constant_type),
        list(aliases.items()),
        signature_aliases=aliases,
    )


# --------------------------------------------------------------------------------------
# GLFW
# --------------------------------------------------------------------------------------

GLFW_FUNCTION = re.compile(
    r"\bGLFWAPI\s+(?P<ret>[^;(){}#]+?)\s*"
    r"\b(?P<name>glfw[A-Z]\w*)\s*"
    r"\((?P<params>[^;{}]*?)\)\s*;"
)

GLFW_TYPE_PATTERNS = (
    re.compile(r"typedef\s+struct\s+\w+\s+(GLFW\w+)\s*;"),
    re.compile(r"\}\s*(GLFW\w+)\s*;"),
    re.compile(r"typedef\s+[^;()]+?\(\s*\*\s*(GLFW\w+)\s*\)\s*\("),
)


def parse_glfw(text: str) -> Library:
    text = strip_comments(text)
    functions = []

    for m in GLFW_FUNCTION.finditer(text):
        signature = m.group(0)

        if re.search(r"\bVk[A-Z]|\bVK_|\bPFN_vk", signature):
            continue

        params = parse_params(m.group("params"))

        if params is None:
            print(
                f"warning: skipping {m.group('name')} (unsupported parameter list)",
                file=sys.stderr,
            )
            continue

        c_name = m.group("name")

        functions.append(
            Function(
                c_name,
                function_name(c_name, "glfw"),
                normalize_type(m.group("ret")),
                params,
            )
        )

    types: dict[str, str] = {}

    for pattern in GLFW_TYPE_PATTERNS:
        for m in pattern.finditer(text):
            c_type = m.group(1)

            types.setdefault(
                c_type,
                GLFW_TYPE_NAMES.get(
                    c_type,
                    c_type.removeprefix("GLFW").lower(),
                ),
            )

    return Library(
        functions,
        collect_constants(text, "GLFW_", glfw_constant_type),
        list(types.items()),
    )


# --------------------------------------------------------------------------------------
# C enums (typedef enum { ... } Name;) -> enum classes
# --------------------------------------------------------------------------------------

C_ENUM = re.compile(r"typedef\s+enum\s+(?:\w+\s*)?\{(?P<body>[^{}]*)\}\s*(?P<name>\w+)\s*;")


def split_top_level(body: str) -> list[str]:
    """Split on commas that are not inside parentheses (`FT_ENC_TAG( 'a', 'b' )`)."""
    parts: list[str] = []
    current: list[str] = []
    depth = 0

    for ch in body:
        depth += ch == "("
        depth -= ch == ")"

        if ch == "," and depth == 0:
            parts.append("".join(current))
            current = []
        else:
            current.append(ch)

    parts.append("".join(current))
    return parts


def parse_c_enums(text: str, lib_prefix: str) -> list[EnumClass]:
    """One enum class per `typedef enum`; the shared prefix of its members is stripped."""
    enums: list[EnumClass] = []

    for m in C_ENUM.finditer(text):
        c_type = m.group("name")

        if not c_type.startswith(lib_prefix):
            continue

        names = []

        for part in split_top_level(m.group("body")):
            # `NAME = value` / `NAME`, or X-macro style `TAG( NAME, 'a', 'b', ... )`
            macro_call = re.match(r"\s*[A-Za-z_]\w*\s*\(\s*([A-Za-z_]\w*)", part)
            plain = re.match(r"\s*([A-Za-z_]\w*)", part)
            first = macro_call or plain

            if first:
                names.append(first.group(1))

        if not names:
            continue

        common = os.path.commonprefix(names)
        prefix = common[: common.rfind("_") + 1]

        if not prefix.startswith(lib_prefix):
            prefix = lib_prefix

        members: list[tuple[str, str]] = []
        used: set[str] = set()

        for c_name in names:
            member = C_ENUM_MEMBER_RENAMES.get(c_name) or safe_identifier(
                c_name[len(prefix) :].lower()
            )

            if member in used:
                print(f"warning: enum {c_type}: duplicate member {member}, skipped", file=sys.stderr)
                continue

            used.add(member)
            members.append((member, c_name))

        enum_name = safe_identifier(to_snake(c_type[len(lib_prefix) :]))
        enums.append(EnumClass(enum_name, "int", members, c_type=c_type))

    return enums


def apply_c_enums(lib: Library, enums: list[EnumClass]) -> None:
    """Add the enum classes and retype every parameter/return of the matching C enum."""
    lib.enums += enums
    by_c_type = {e.c_type: e for e in enums}
    class_names = {e.name for e in enums}

    lib.type_aliases = [
        (c_type, alias)
        for c_type, alias in lib.type_aliases
        if c_type not in by_c_type and alias not in class_names
    ]

    for fn in lib.functions:
        e = by_c_type.get(fn.ret)

        if e:
            fn.ret_enum, fn.ret_enum_base = e.name, e.c_type

        for p in fn.params:
            e = by_c_type.get(p.type)

            if e and not p.array:
                p.enum, p.enum_base = e.name, e.c_type


# --------------------------------------------------------------------------------------
# FreeType
# --------------------------------------------------------------------------------------

FT_FUNCTION = re.compile(
    r"\bFT_EXPORT\(\s*(?P<ret>[^()]+?)\s*\)\s*"
    r"(?P<name>FT_[A-Za-z]\w*)\s*"
    r"\((?P<params>[^;{}]*?)\)\s*;"
)

FT_TYPE_PATTERNS = (
    re.compile(r"\}\s*(FT_\w+)\s*;"),  # typedef struct/enum {...} FT_Name;
    re.compile(r"typedef\s+[\w\s*]*?[\s*](FT_\w+)\s*;"),  # typedef int FT_Error; / struct ptrs
    re.compile(r"typedef\s+[^;()]+?\(\s*\*\s*(FT_\w+)\s*\)\s*\("),  # callbacks
)

FT_FUNCTION_LIKE_MACRO = re.compile(r"^[ \t]*#[ \t]*define[ \t]+(FT_\w+)\(", re.M)


def parse_freetype(texts: list[str]) -> Library:
    text = "\n".join(strip_comments(t) for t in texts)
    functions: list[Function] = []

    for m in FT_FUNCTION.finditer(text):
        params = parse_params(m.group("params"))
        c_name = m.group("name")

        if params is None:
            print(f"warning: skipping {c_name} (unsupported parameter list)", file=sys.stderr)
            continue

        functions.append(
            Function(c_name, function_name(c_name, "FT_"), normalize_type(m.group("ret")), params)
        )

    taken = {fn.cpp_name for fn in functions}
    types: dict[str, str] = {}

    for pattern in FT_TYPE_PATTERNS:
        for m in pattern.finditer(text):
            c_type = m.group(1)
            alias = safe_identifier(to_snake(c_type[len("FT_") :]))

            # A type and a function cannot share a name in one namespace.
            if alias in taken or alias in types.values():
                continue

            types.setdefault(c_type, alias)

    enums = parse_c_enums(text, "FT_")
    known = {c_name for e in enums for _, c_name in e.members}
    known |= set(FT_FUNCTION_LIKE_MACRO.findall(text))

    lib = Library(
        functions,
        collect_constants(text, "FT_", glfw_constant_type, extra_known=known),
        list(types.items()),
    )

    apply_c_enums(lib, enums)
    return lib


# --------------------------------------------------------------------------------------
# Enum classes
# --------------------------------------------------------------------------------------


def load_enum_config(library: str, extra: dict | None) -> dict:
    config = {k: dict(v) for k, v in DEFAULT_ENUMS.get(library, {}).items()}

    for section in ("enums", "params", "returns"):
        config.setdefault(section, {})

    if extra:
        for section in ("enums", "params", "returns"):
            config[section] = {
                **config[section],
                **extra.get(library, {}).get(section, {}),
            }

    return config


def apply_enums(lib: Library, config: dict, c_prefix: str) -> None:
    by_name = {c.c_name: c for c in lib.constants}
    consumed: set[str] = set()

    for name, spec in config["enums"].items():
        prefix = spec.get("prefix", c_prefix)
        wanted = list(spec.get("members", []))

        if "match" in spec:
            pattern = re.compile(spec["match"])

            wanted += [c for c in by_name if pattern.fullmatch(c) and c not in wanted]

        excluded = set(spec.get("exclude", []))
        members: list[tuple[str, str]] = []
        seen_names: set[str] = set()

        for c_name in wanted:
            if c_name in excluded:
                continue

            if c_name not in by_name:
                print(
                    f"warning: enum {name}: {c_name} not found in header, skipped",
                    file=sys.stderr,
                )
                continue

            rest = c_name[len(prefix) :] if c_name.startswith(prefix) else c_name

            member = spec.get("rename", {}).get(rest) or rest.lower()

            if member[0].isdigit():
                member = spec.get("digit_prefix", "_") + member

            member = safe_identifier(member)

            if member in seen_names:
                print(
                    f"warning: enum {name}: duplicate member {member}, skipped",
                    file=sys.stderr,
                )
                continue

            seen_names.add(member)
            members.append((member, c_name))
            consumed.add(c_name)

        if members:
            lib.enums.append(EnumClass(name, spec.get("type", "int"), members))

    lib.constants = [c for c in lib.constants if c.c_name not in consumed]

    enums = {e.name: e for e in lib.enums}

    for fn in lib.functions:
        ret_enum = config["returns"].get(fn.c_name)

        if ret_enum in enums:
            fn.ret_enum = ret_enum
            fn.ret_enum_base = enums[ret_enum].c_type or enums[ret_enum].base

        for p in fn.params:
            target = config["params"].get(f"{fn.c_name}.{p.orig}")

            if target in enums:
                p.enum = target
                p.enum_base = enums[target].c_type or enums[target].base


# --------------------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------------------


def wrap(head: str, items: list[str], tail: str) -> list[str]:
    one = head + ", ".join(items) + tail

    if len(one) <= LINE_LIMIT or not items:
        return [one]

    lead = head[: len(head) - len(head.lstrip())]
    lines = [head]

    lines += [
        f"{lead}{INDENT}{item}{',' if i < len(items) - 1 else ''}"
        for i, item in enumerate(items)
    ]

    lines.append(f"{lead}{tail}")

    return lines


@dataclass
class Options:
    nodiscard: bool
    check_macro: str
    aliases: dict[str, str]


def render_function(fn: Function, opts: Options) -> list[str]:
    ty = lambda t: alias_type(t, opts.aliases)

    ret = fn.ret_enum or ty(fn.ret)
    returns_value = fn.ret != "void"

    attr = "[[nodiscard]] " if opts.nodiscard and returns_value else ""

    decls = [f"{p.enum or ty(p.type)} {p.name}{p.array}" for p in fn.params]

    args = [
        f"static_cast<{ty(p.enum_base)}>({p.name})" if p.enum else p.name
        for p in fn.params
    ]

    lines = wrap(
        f"{attr}inline {ret} {fn.cpp_name}(",
        decls,
        ") {",
    )

    call, tail = f"::{fn.c_name}(", ");"

    if fn.ret_enum:
        call = f"static_cast<{fn.ret_enum}>({call}"
        tail = "));"

    do_check = fn.check and opts.check_macro

    if not returns_value:
        lines += wrap(
            f"{INDENT}{call}",
            args,
            tail,
        )

        if do_check:
            lines.append(f"{INDENT}{opts.check_macro}();")

    elif do_check:
        result = "result"

        while result in {p.name for p in fn.params}:
            result += "_"

        lines += wrap(
            f"{INDENT}{ret} {result} = {call}",
            args,
            tail,
        )

        lines += [
            f"{INDENT}{opts.check_macro}();",
            f"{INDENT}return {result};",
        ]

    else:
        lines += wrap(
            f"{INDENT}return {call}",
            args,
            tail,
        )

    lines.append("}")

    return lines


def render_enum(e: EnumClass, aliases: dict[str, str]) -> list[str]:
    lines = [f"enum class {e.name} : {alias_type(e.base, aliases)} {{"]

    lines += [f"{INDENT}{member} = {c_name}," for member, c_name in e.members]

    lines.append("};")

    return lines


def render_file(
    *,
    directory: str,
    filename: str,
    description: str,
    spdx: str,
    preamble: list[str],
    includes: list[str],
    namespace: str,
    body: list[str],
    pragma_shadow: bool = False,
) -> str:
    guard = re.sub(
        r"[^A-Za-z0-9]",
        "_",
        f"{directory}/{filename}",
    ).upper()

    out: list[str] = []

    if spdx:
        out.append(f"// SPDX-License-Identifier: {spdx}")

    out += [
        f"// {filename} - {description} "
        "Generated by gen_wrappers.py; do not edit by hand.",
        "",
        f"#ifndef {guard}",
        f"#define {guard}",
        "",
        *preamble,
        *[f"#include {inc}" for inc in includes],
        "",
    ]

    if pragma_shadow:
        out += [
            "#if defined(__GNUC__)",
            "#pragma GCC diagnostic push",
            '#pragma GCC diagnostic ignored "-Wshadow"',
            "#endif",
            "",
        ]

    out += [
        f"namespace {namespace} {{",
        "",
        *body,
        "",
        f"}} // namespace {namespace}",
    ]

    if pragma_shadow:
        out += [
            "",
            "#if defined(__GNUC__)",
            "#pragma GCC diagnostic pop",
            "#endif",
        ]

    out += [
        "",
        f"#endif // {guard}",
        "",
    ]

    return "\n".join(out)


# --------------------------------------------------------------------------------------
# OpenGL error checking
# --------------------------------------------------------------------------------------


def render_gl_check_body() -> list[str]:
    return [
        "inline const char* error_name(enum_t error) {",
        "    switch (error) {",
        "        case GL_INVALID_ENUM:",
        '            return "GL_INVALID_ENUM";',
        "        case GL_INVALID_VALUE:",
        '            return "GL_INVALID_VALUE";',
        "        case GL_INVALID_OPERATION:",
        '            return "GL_INVALID_OPERATION";',
        "        case GL_INVALID_FRAMEBUFFER_OPERATION:",
        '            return "GL_INVALID_FRAMEBUFFER_OPERATION";',
        "        case GL_OUT_OF_MEMORY:",
        '            return "GL_OUT_OF_MEMORY";',
        "        default:",
        '            return "UNKNOWN_ERROR";',
        "    }",
        "}",
        "",
        "inline void check_error(const char* function) {",
        "    for (enum_t error = ::glGetError(); error != GL_NO_ERROR;",
        "         error = ::glGetError()) {",
        '        std::cerr << "GL error in gl::" << function << ": "',
        '                  << error_name(error) << "\\n";',
        "    }",
        "}",
    ]


def render_gl_check_macro(namespace: str, macro: str) -> list[str]:
    return [
        "",
        "#ifndef NDEBUG",
        f"#define {macro}() ::{namespace}::check_error(__func__)",
        "#else",
        f"#define {macro}() ((void)0)",
        "#endif",
    ]


# --------------------------------------------------------------------------------------
# Functions rendering
# --------------------------------------------------------------------------------------


def render_functions_body(lib: Library, opts: Options) -> list[str]:
    body: list[str] = []
    seen: set[tuple] = set()

    for fn in lib.functions:
        key = (
            fn.cpp_name,
            tuple(p.enum or p.type for p in fn.params),
        )

        if key in seen:
            print(
                f"warning: duplicate wrapper {fn.cpp_name} ({fn.c_name}) skipped",
                file=sys.stderr,
            )
            continue

        seen.add(key)

        if body:
            body.append("")

        body += render_function(fn, opts)

    return body


# --------------------------------------------------------------------------------------
# CLI helpers
# --------------------------------------------------------------------------------------


def default_include(path: Path) -> str:
    parent = path.parent.name
    return f"<{parent}/{path.name}>" if parent else f"<{path.name}>"


def find_style_file(explicit: Path | None) -> Path | None:
    candidates = [explicit] if explicit else []

    candidates += [
        Path.cwd() / "_clang-format",
        Path.cwd() / ".clang-format",
    ]

    candidates += [
        Path(__file__).resolve().parent / n for n in ("_clang-format", ".clang-format")
    ]

    return next(
        (c for c in candidates if c and c.is_file()),
        None,
    )


def run_clang_format(path: Path, style_file: Path | None) -> None:
    exe = shutil.which("clang-format")

    if exe is None:
        print(
            "note: clang-format not found, leaving output as generated",
            file=sys.stderr,
        )
        return

    style = f"--style=file:{style_file}" if style_file else "--style=file"

    subprocess.run(
        [exe, "-i", style, str(path)],
        check=True,
    )


class Writer:
    def __init__(
        self,
        out_dir: Path,
        ext: str,
        spdx: str,
        fmt: bool,
        style_file: Path | None,
        include_prefix: str | None = None,
    ):
        self.out_dir = out_dir
        self.include_prefix = include_prefix
        self.ext = ext
        self.spdx = spdx
        self.fmt = fmt
        self.style_file = style_file
        self.written: list[Path] = []

    def include(self, namespace: str, filename: str) -> str:
        """Return the include path for a generated header.

        --include-prefix overrides the path derived from --out-dir.
        For example, --out-dir src/wrap --include-prefix wrap produces
        <wrap/gl/gl-types.h>.
        """
        if self.include_prefix is not None:
            prefix = self.include_prefix.replace("\\", "/").strip("/")
        else:
            include_root = self.out_dir

            if include_root.is_absolute():
                try:
                    include_root = include_root.relative_to(Path.cwd())
                except ValueError:
                    include_root = Path(include_root.name)

            prefix = include_root.as_posix().strip("/")

        generated_path = f"{namespace}/{filename}"

        if prefix in ("", "."):
            return f"<{generated_path}>"

        return f"<{prefix}/{generated_path}>"

    def write(
        self,
        namespace: str,
        stem: str,
        **kwargs,
    ) -> str:
        filename = f"{stem}{self.ext}"
        path = self.out_dir / namespace / filename

        path.parent.mkdir(parents=True, exist_ok=True)

        path.write_text(
            render_file(
                directory=namespace,
                filename=filename,
                spdx=self.spdx,
                namespace=namespace,
                **kwargs,
            )
        )

        if self.fmt:
            run_clang_format(path, self.style_file)

        self.written.append(path)

        return self.include(namespace, filename)


def write_umbrella(
    writer: Writer,
    namespace: str,
    includes: list[str],
    description: str,
) -> None:
    writer.write(
        namespace,
        namespace,
        description=description,
        preamble=[],
        includes=includes,
        body=[],
    )


def emit_library(
    writer: Writer,
    ns: str,
    lib: Library,
    *,
    label: str,
    includes: list[str],
    preamble: list[str],
    no_constants: bool,
    nodiscard: bool,
) -> None:
    """Write <ns>-types / -constants / -functions and the <ns> umbrella for a C library."""
    opts = Options(nodiscard, "", {})

    type_body = [f"using {alias} = {c_type};" for c_type, alias in lib.type_aliases]

    for e in lib.enums:
        type_body += ["", *render_enum(e, {})]

    # Parameters like `window` deliberately share a name with the alias `window`; the
    # generated files silence GCC's -Wshadow for themselves (pragma_shadow).
    types_inc = writer.write(
        ns,
        f"{ns}-types",
        description=f"Type aliases and enum classes for {label}.",
        preamble=preamble,
        includes=includes,
        body=type_body,
        pragma_shadow=True,
    )

    umbrella_includes = [types_inc]

    if not no_constants:
        writer.write(
            ns,
            f"{ns}-constants",
            description=f"{label} constants.",
            preamble=[],
            includes=[types_inc],
            body=[f"inline constexpr {c.cpp_type} {c.cpp_name} = {c.c_name};" for c in lib.constants],
        )
        umbrella_includes.append(writer.include(ns, f"{ns}-constants{writer.ext}"))

    writer.write(
        ns,
        f"{ns}-functions",
        description=f"{label} function wrappers.",
        preamble=[],
        includes=[types_inc],
        body=render_functions_body(lib, opts),
        pragma_shadow=True,
    )
    umbrella_includes.append(writer.include(ns, f"{ns}-functions{writer.ext}"))

    write_umbrella(writer, ns, umbrella_includes, f"Complete {label} wrapper.")

    print(
        f"{ns}: {len(lib.functions)} functions, {len(lib.constants)} constants, "
        f"{len(lib.enums)} enum classes, {len(lib.type_aliases)} type aliases"
    )


# --------------------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Generate thin snake_case C++ wrappers for glad and GLFW.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )

    ap.add_argument(
        "--glad",
        type=Path,
        metavar="HEADER",
        help="glad header (glad/gl.h or glad/glad.h)",
    )

    ap.add_argument(
        "--glfw",
        type=Path,
        nargs="?",
        const=Path(SYSTEM_GLFW_HEADER),
        metavar="HEADER",
        help=f"GLFW header; without a value uses {SYSTEM_GLFW_HEADER}",
    )

    ap.add_argument(
        "--ft",
        type=Path,
        nargs="*",
        default=None,
        metavar="HEADER",
        help=(
            "FreeType headers (freetype.h, plus fttypes.h / ftimage.h for their types and "
            f"enums); without a value uses the system copies in {Path(SYSTEM_FT_HEADERS[0]).parent}"
        ),
    )

    ap.add_argument(
        "--out-dir",
        type=Path,
        default=Path("."),
        help="gl/ and glfw/ are created inside",
    )

    ap.add_argument(
        "--include-prefix",
        default=None,
        metavar="PREFIX",
        help=(
            "include prefix for generated headers; for example, use "
            "'wrap' with --out-dir src/wrap and src on the compiler include path"
        ),
    )

    ap.add_argument(
        "--gl-namespace",
        default="gl",
        help="namespace and directory for OpenGL",
    )

    ap.add_argument(
        "--glfw-namespace",
        default="glfw",
        help="namespace and directory for GLFW",
    )

    ap.add_argument(
        "--ft-namespace",
        default="ft",
        help="namespace and directory for FreeType",
    )

    ap.add_argument(
        "--ft-include",
        action="append",
        metavar="INC",
        help="#include for FreeType, e.g. '<freetype/freetype.h>' (repeatable)",
    )

    ap.add_argument(
        "--glad-include",
        metavar="INC",
        help="#include for glad, e.g. '<glad/gl.h>'",
    )

    ap.add_argument(
        "--glfw-include",
        metavar="INC",
        help="#include for GLFW, e.g. '<GLFW/glfw3.h>'",
    )

    ap.add_argument(
        "--ext",
        default=".h",
        help="extension for generated headers",
    )

    ap.add_argument(
        "--spdx",
        default="MIT",
        help="SPDX-License-Identifier line; '' to omit",
    )

    ap.add_argument(
        "--gl-check-macro",
        default="GL_CHECK",
        help="macro called after each GL call",
    )

    ap.add_argument(
        "--gl-check-include",
        metavar="INC",
        help=(
            "include your own header that defines the check macro, e.g. "
            "'<gl/gl-check.h>'; when given, gl-check.h is not generated"
        ),
    )

    ap.add_argument(
        "--no-check",
        action="store_true",
        help="do not generate or use GL_CHECK",
    )

    ap.add_argument(
        "--enums-file",
        type=Path,
        help="JSON with extra enum classes",
    )

    ap.add_argument(
        "--no-split-suffix",
        action="store_true",
        help="get_shaderiv, not get_shader_iv",
    )

    ap.add_argument(
        "--nodiscard",
        action="store_true",
        help="mark value-returning wrappers [[nodiscard]]",
    )

    ap.add_argument(
        "--no-constants",
        action="store_true",
        help="do not emit constants headers",
    )

    ap.add_argument(
        "--no-format",
        action="store_true",
        help="do not run clang-format on the output",
    )

    ap.add_argument(
        "--style-file",
        type=Path,
        help="clang-format file (default: ./_clang-format)",
    )

    args = ap.parse_args(argv)

    if not args.glad and not args.glfw and args.ft is None:
        ap.error("give at least one of --glad / --glfw / --ft")

    ft_headers = (args.ft if args.ft is not None else []) or (
        [Path(h) for h in SYSTEM_FT_HEADERS] if args.ft is not None else []
    )

    for given in (args.glad, args.glfw, args.enums_file, *ft_headers):
        if given and not given.is_file():
            ap.error(f"{given}: no such file")

    extra_enums = json.loads(args.enums_file.read_text()) if args.enums_file else None

    style_file = None if args.no_format else find_style_file(args.style_file)

    writer = Writer(
        args.out_dir,
        args.ext,
        args.spdx,
        not args.no_format,
        style_file,
        args.include_prefix,
    )

    # ------------------------------------------------------------------
    # OpenGL
    # ------------------------------------------------------------------

    if args.glad:
        ns = args.gl_namespace

        lib = parse_glad(
            args.glad.read_text(errors="replace"),
            split_suffix=not args.no_split_suffix,
            check=not args.no_check,
        )

        apply_enums(
            lib,
            load_enum_config("gl", extra_enums),
            "GL_",
        )

        opts = Options(
            args.nodiscard,
            "" if args.no_check else args.gl_check_macro,
            lib.signature_aliases,
        )

        type_body = [f"using {alias} = {c_type};" for c_type, alias in lib.type_aliases]

        for e in lib.enums:
            type_body += [
                "",
                *render_enum(e, lib.signature_aliases),
            ]

        types_inc = writer.write(
            ns,
            f"{ns}-types",
            description="Type aliases for OpenGL.",
            preamble=[],
            includes=[args.glad_include or default_include(args.glad)],
            body=type_body,
        )

        # GL_CHECK header: yours if --gl-check-include is given, otherwise generated.
        check_inc = ""

        if not args.no_check:
            if args.gl_check_include:
                check_inc = args.gl_check_include
            else:
                check_inc = writer.write(
                    ns,
                    f"{ns}-check",
                    description="Debug-only OpenGL error checking.",
                    preamble=[],
                    includes=[
                        types_inc,
                        "<iostream>",
                    ],
                    body=(
                        render_gl_check_body()
                        + render_gl_check_macro(
                            ns,
                            args.gl_check_macro,
                        )
                    ),
                )

        # Generate constants.
        if not args.no_constants:
            writer.write(
                ns,
                f"{ns}-constants",
                description="OpenGL constants.",
                preamble=[],
                includes=[types_inc],
                body=[
                    f"inline constexpr "
                    f"{alias_type(c.cpp_type, lib.signature_aliases)} "
                    f"{c.cpp_name} = {c.c_name};"
                    for c in lib.constants
                ],
            )

        # Generate functions.
        function_includes = [types_inc]

        if check_inc:
            function_includes.insert(0, check_inc)

        writer.write(
            ns,
            f"{ns}-functions",
            description="OpenGL function wrappers.",
            preamble=[],
            includes=function_includes,
            body=render_functions_body(lib, opts),
        )

        # Generate umbrella header.
        umbrella_includes = [types_inc]

        if not args.no_constants:
            umbrella_includes.append(writer.include(ns, f"{ns}-constants{args.ext}"))

        umbrella_includes.append(writer.include(ns, f"{ns}-functions{args.ext}"))

        write_umbrella(
            writer,
            ns,
            umbrella_includes,
            "Complete OpenGL wrapper.",
        )

        print(
            f"{ns}: {len(lib.functions)} functions, "
            f"{len(lib.constants)} constants, "
            f"{len(lib.enums)} enum classes"
        )

    # ------------------------------------------------------------------
    # GLFW
    # ------------------------------------------------------------------

    if args.glfw:
        lib = parse_glfw(args.glfw.read_text(errors="replace"))
        apply_enums(lib, load_enum_config("glfw", extra_enums), "GLFW_")

        emit_library(
            writer,
            args.glfw_namespace,
            lib,
            label="GLFW",
            includes=[args.glfw_include or default_include(args.glfw)],
            # glad supplies the GL declarations; stop GLFW from including a system GL
            # header, which would also make include order matter.
            preamble=[
                "#ifndef GLFW_INCLUDE_NONE",
                "#define GLFW_INCLUDE_NONE",
                "#endif",
                "",
            ],
            no_constants=args.no_constants,
            nodiscard=args.nodiscard,
        )

    # ------------------------------------------------------------------
    # FreeType
    # ------------------------------------------------------------------

    if args.ft is not None:
        headers = args.ft or [Path(h) for h in SYSTEM_FT_HEADERS]

        lib = parse_freetype([h.read_text(errors="replace") for h in headers])
        apply_enums(lib, load_enum_config("ft", extra_enums), "FT_")

        emit_library(
            writer,
            args.ft_namespace,
            lib,
            label="FreeType",
            includes=args.ft_include or [default_include(h) for h in headers],
            preamble=[],
            no_constants=args.no_constants,
            nodiscard=args.nodiscard,
        )

    # ------------------------------------------------------------------
    # Summary
    # ------------------------------------------------------------------

    for path in writer.written:
        print(f"  wrote {path}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
