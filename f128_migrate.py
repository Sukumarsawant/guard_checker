#!/usr/bin/env python3

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path


# ---------------------------------------------------------------------------
# Repository location
#
# Expected layout:
#
# VM/
# ├── llvm-project/
# └── scripts/
#     └── f128_migrate.py
# ---------------------------------------------------------------------------

ROOT = Path(__file__).resolve().parent.parent / "llvm-project"


class MigrationError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# Basic file helpers
# ---------------------------------------------------------------------------

def read_lf(path: Path) -> str:
    """Read a UTF-8 file and normalize all line endings to LF."""
    if not path.exists():
        raise MigrationError(f"Missing file: {path}")

    data = path.read_text(encoding="utf-8")

    return data.replace("\r\n", "\n").replace("\r", "\n")


def write_lf(path: Path, text: str) -> None:
    """Write the file using explicit LF line endings."""
    path.write_text(
        text.replace("\r\n", "\n"),
        encoding="utf-8",
        newline="\n",
    )


def rel(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def require(text: str, needle: str, path: Path) -> None:
    if needle not in text:
        raise MigrationError(
            f"{rel(path)}: required anchor not found:\n"
            f"{needle!r}"
        )


def require_once(text: str, needle: str, path: Path) -> None:
    count = text.count(needle)

    if count != 1:
        raise MigrationError(
            f"{rel(path)}: expected exactly one occurrence of:\n"
            f"{needle!r}\n"
            f"found {count}"
        )


def replace_once(
    text: str,
    old: str,
    new: str,
    path: Path,
) -> str:
    """Replace exactly one occurrence or fail."""
    require_once(text, old, path)
    return text.replace(old, new, 1)


def remove_once(
    text: str,
    old: str,
    path: Path,
) -> str:
    return replace_once(text, old, "", path)


def collapse_blank_runs(text: str) -> str:
    """Collapse runs of 2+ blank lines down to a single blank line.

    Removing the `#include "include/llvm-libc-types/float128.h"` line and the
    `#ifdef` / `#endif` guard pair leaves the blank lines that surrounded them
    behind, producing 3-4 consecutive newlines.  Upstream keeps exactly one.
    """
    return re.sub(r"\n{3,}", "\n\n", text)


def strip_guard_block(text: str, path: Path) -> str:
    """Remove the legacy float128 include and native-float128 guard pair.

    Also normalizes the blank lines those removals leave behind so the result
    matches the upstream ceilf128 reference formatting.
    """
    text = remove_once(
        text,
        '#include "include/llvm-libc-types/float128.h"\n',
        path,
    )

    text = remove_once(
        text,
        "#ifdef LIBC_TYPES_HAS_NATIVE_FLOAT128\n",
        path,
    )

    # The closing guard must carry its comment; falling back to a bare
    # "#endif" risks deleting the file's own include guard instead.
    closing = "#endif // LIBC_TYPES_HAS_NATIVE_FLOAT128\n"

    if closing not in text:
        raise MigrationError(
            f"{rel(path)}: could not find the commented closing guard\n"
            f"{closing!r}\n"
            "Refusing to guess which #endif to remove."
        )

    text = remove_once(text, closing, path)

    return collapse_blank_runs(text)


def find_signature(text: str, name: str, path: Path) -> re.Match:
    """Locate `float128 <name>(<params>)` and return the match.

    Functions in this family take one or two float128 arguments (fmax, fdim,
    copysign, ... take two), so the parameter list must not be hard-coded.
    """
    match = re.search(
        rf"float128\s+{re.escape(name)}\s*\((?P<params>[^)]*)\)",
        text,
    )

    if not match:
        raise MigrationError(
            f"{rel(path)}: could not find a "
            f"'float128 {name}(...)' declaration."
        )

    return match


def parse_params(params: str) -> list[str]:
    """Return the parameter names, or [] if any parameter is not float128.

    `"float128 x, float128 y"` -> `["x", "y"]`.  A non-float128 parameter
    (nanf128 takes `const char *`, fromfpf128 takes an int) yields [] so the
    caller can reject the function.
    """
    names = []

    for part in params.split(","):
        part = part.strip()

        if not part:
            return []

        match = re.fullmatch(r"float128\s+([A-Za-z_][A-Za-z0-9_]*)", part)

        if not match:
            return []

        names.append(match.group(1))

    return names


def insert_fputil_include(text: str, path: Path, header: str) -> str:
    """Insert an "src/__support/FPUtil/<header>" include in sorted position.

    Upstream sorts includes within a block, so the new include goes in
    alphabetical order among the existing "src/__support/..." includes rather
    than after a hard-coded anchor.  ("FPUtil/float128.h" sorts after
    "FPUtil/NearestIntegerOperations.h" because uppercase precedes lowercase.)
    """
    include = f'#include "src/__support/FPUtil/{header}"\n'

    if include in text:
        return text

    includes = list(
        re.finditer(r'^#include "(src/__support/[^"]+)"\n', text, re.MULTILINE)
    )

    if not includes:
        raise MigrationError(
            f"{rel(path)}: no src/__support includes found to sort against."
        )

    key = f"src/__support/FPUtil/{header}"

    for match in includes:
        if match.group(1) > key:
            return text[: match.start()] + include + text[match.start() :]

    # Sorts after every existing entry.
    last = includes[-1]
    return text[: last.end()] + include + text[last.end() :]


# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

def support_math_path(name: str) -> Path:
    return ROOT / "libc/src/__support/math" / f"{name}.h"


def shared_math_path(name: str) -> Path:
    return ROOT / "libc/shared/math" / f"{name}.h"


def entrypoint_path(name: str) -> Path:
    return ROOT / "libc/src/math" / f"{name}.h"


def generic_cpp_path(name: str) -> Path:
    return ROOT / "libc/src/math/generic" / f"{name}.cpp"


def support_cmake_path() -> Path:
    return ROOT / "libc/src/__support/math/CMakeLists.txt"


def generic_cmake_path() -> Path:
    return ROOT / "libc/src/math/generic/CMakeLists.txt"


def smoke_cmake_path() -> Path:
    return ROOT / "libc/test/src/math/smoke/CMakeLists.txt"


def smoke_test_path(name: str) -> Path:
    return ROOT / "libc/test/src/math/smoke" / f"{name}_test.cpp"


def shared_test_path() -> Path:
    return ROOT / "libc/test/shared/shared_math_test.cpp"


def shared_constexpr_test_path() -> Path:
    return ROOT / "libc/test/shared/shared_math_constexpr_test.cpp"


ENTRYPOINT_CONFIGS = [
    "libc/config/baremetal/aarch64/entrypoints.txt",
    "libc/config/baremetal/arm/entrypoints.txt",
    "libc/config/baremetal/riscv/entrypoints.txt",
    "libc/config/darwin/aarch64/entrypoints.txt",
    "libc/config/darwin/x86_64/entrypoints.txt",
    "libc/config/freebsd/x86_64/entrypoints.txt",
    "libc/config/gpu/amdgpu/entrypoints.txt",
    "libc/config/gpu/nvptx/entrypoints.txt",
    "libc/config/linux/aarch64/entrypoints.txt",
    "libc/config/linux/arm/entrypoints.txt",
    "libc/config/linux/riscv/entrypoints.txt",
    "libc/config/linux/x86_64/entrypoints.txt",
    "libc/config/windows/entrypoints.txt",
]


# ---------------------------------------------------------------------------
# Sanity checks
# ---------------------------------------------------------------------------

def validate_repository() -> None:
    if not ROOT.exists():
        raise MigrationError(
            f"LLVM repository not found:\n{ROOT}\n\n"
            "Expected layout:\n"
            "VM/llvm-project\n"
            "VM/scripts/f128_migrate.py"
        )

    if not (ROOT / ".git").exists():
        raise MigrationError(
            f"{ROOT} does not appear to be an LLVM git checkout."
        )

    if not (ROOT / "libc").exists():
        raise MigrationError(
            f"{ROOT} does not contain libc/."
        )


def validate_name(name: str) -> None:
    if not name.endswith("f128"):
        raise MigrationError(
            f"{name!r} does not end with 'f128'."
        )


# ---------------------------------------------------------------------------
# Applicability
# ---------------------------------------------------------------------------

def validate_applicability(name: str) -> None:
    """
    Only elementary f128 wrappers are supported.

    Functions involving DyadicFloat or explicit float128 casts require
    manual handling and must be rejected.
    """

    path = support_math_path(name)
    text = read_lf(path)

    forbidden = [
        "DyadicFloat",
        "static_cast<float128>",
        "static_cast<Float128>",
    ]

    found = [item for item in forbidden if item in text]

    if found:
        raise MigrationError(
            f"{name} is not supported by this automated migration.\n\n"
            f"Found in {rel(path)}:\n"
            + "".join(f"  - {item}\n" for item in found)
            + "\nThis tool only handles elementary f128 wrappers.\n"
              "No files have been modified."
        )

    signature = find_signature(text, name, path)

    params = parse_params(signature.group("params"))

    if not params:
        raise MigrationError(
            f"{name}: could not parse a float128 parameter list from\n"
            f"  {signature.group(0)}\n"
            "Only functions whose parameters are all float128 are "
            "supported."
        )


# ---------------------------------------------------------------------------
# 1. libc/src/__support/math/{NAME}.h
# ---------------------------------------------------------------------------

def transform_support_math(
    name: str,
) -> tuple[Path, str]:

    path = support_math_path(name)
    text = read_lf(path)

    # Drop the legacy include and the native-float128 guard pair, normalizing
    # the blank lines they leave behind.
    text = strip_guard_block(text, path)

    # Add the Float128 include in sorted position.  The surrounding includes
    # differ per function (NearestIntegerOperations.h for rounding functions,
    # ManipulationFunctions.h for logb, ...), so sort rather than anchor.
    text = insert_fputil_include(text, path, "float128.h")

    # Add the using declaration as the first statement in namespace math,
    # separated by blank lines on both sides to match upstream.
    namespace = "namespace math {\n"

    require(text, namespace, path)

    using = "using LIBC_NAMESPACE::fputil::Float128;\n"

    if using not in text:
        text = replace_once(
            text,
            namespace + "\n",
            namespace + "\n" + using + "\n",
            path,
        )

    # Change the function signature, however many float128 parameters it has.
    signature = find_signature(text, name, path)

    new_signature = (
        f"Float128 {name}("
        + signature.group("params").replace("float128", "Float128")
        + ")"
    )

    text = replace_once(
        text,
        signature.group(0),
        new_signature,
        path,
    )

    return path, text


# ---------------------------------------------------------------------------
# 2. libc/shared/math/{NAME}.h
# ---------------------------------------------------------------------------

def transform_shared_math(
    name: str,
) -> tuple[Path, str]:

    path = shared_math_path(name)
    text = read_lf(path)

    text = strip_guard_block(text, path)

    return path, text


# ---------------------------------------------------------------------------
# 3. libc/src/math/{NAME}.h
# ---------------------------------------------------------------------------

def transform_entrypoint(
    name: str,
) -> tuple[Path, str]:

    path = entrypoint_path(name)
    text = read_lf(path)

    # Sorts before "src/__support/macros/...", so this lands first in the
    # block -- matching upstream.
    text = insert_fputil_include(text, path, "float128.h")

    namespace = "namespace LIBC_NAMESPACE_DECL {\n"

    require(text, namespace, path)

    alias = (
        "#ifndef LIBC_TYPES_HAS_NATIVE_FLOAT128\n"
        "using float128 = LIBC_NAMESPACE::fputil::Float128;\n"
        "#endif // LIBC_TYPES_HAS_NATIVE_FLOAT128\n"
    )

    # The alias must sit *inside* the namespace: at global scope it would
    # declare ::float128 rather than LIBC_NAMESPACE::float128.
    if alias not in text:
        text = replace_once(
            text,
            namespace + "\n",
            namespace + "\n" + alias + "\n",
            path,
        )

    # The declaration keeps the float128 spelling; just confirm it is there.
    find_signature(text, name, path)

    return path, text


# ---------------------------------------------------------------------------
# 4. libc/src/math/generic/{NAME}.cpp
# ---------------------------------------------------------------------------

def transform_generic_cpp(
    name: str,
) -> tuple[Path, str]:

    path = generic_cpp_path(name)
    text = read_lf(path)

    bit_include = '#include "src/__support/CPP/bit.h"\n'

    # LLVM style keeps the file's own header first, then sorts the rest.  So
    # this goes *after* `#include "src/math/{name}.h"`, not at the very top.
    if bit_include not in text:
        own_header = f'#include "src/math/{name}.h"\n'

        require(text, own_header, path)

        text = replace_once(
            text,
            own_header,
            own_header + bit_include,
            path,
        )

    namespace = "namespace LIBC_NAMESPACE_DECL {\n"

    require(text, namespace, path)

    using = "using LIBC_NAMESPACE::fputil::Float128;\n"

    if using not in text:
        text = replace_once(
            text,
            namespace + "\n",
            namespace + "\n" + using + "\n",
            path,
        )

    # Wrap the call, bit_casting every argument and the result.  The argument
    # names come from the LLVM_LIBC_FUNCTION signature in this file.
    entry_signature = re.search(
        rf"LLVM_LIBC_FUNCTION\(\s*float128\s*,\s*{re.escape(name)}\s*,"
        rf"\s*\((?P<params>[^)]*)\)\s*\)",
        text,
    )

    if not entry_signature:
        raise MigrationError(
            f"{rel(path)}: LLVM_LIBC_FUNCTION signature for {name} "
            "not found."
        )

    args = parse_params(entry_signature.group("params"))

    if not args:
        raise MigrationError(
            f"{rel(path)}: unsupported parameter list "
            f"{entry_signature.group('params')!r}."
        )

    old = f"return math::{name}({', '.join(args)});"

    require(text, old, path)

    casted = ", ".join(f"cpp::bit_cast<Float128>({arg})" for arg in args)

    new = (
        f"return cpp::bit_cast<float128>("
        f"math::{name}({casted}));"
    )

    text = replace_once(
        text,
        old,
        new,
        path,
    )

    return path, text


# ---------------------------------------------------------------------------
# CMake helper
# ---------------------------------------------------------------------------

def find_cmake_target(
    text: str,
    target: str,
    path: Path,
) -> tuple[int, int, str]:

    # Match the target name and capture through the closing ).
    pattern = re.compile(
        rf"(?ms)"
        rf"(?P<block>"
        rf"(?:(?!\n[A-Za-z_][A-Za-z0-9_]*\().)*?"
        rf"\b{re.escape(target)}\b"
        rf".*?"
        rf"\n\)"
        rf")"
    )

    match = pattern.search(text)

    if not match:
        raise MigrationError(
            f"{rel(path)}: CMake target {target!r} not found."
        )

    return (
        match.start("block"),
        match.end("block"),
        match.group("block"),
    )


# ---------------------------------------------------------------------------
# 5. libc/src/__support/math/CMakeLists.txt
# ---------------------------------------------------------------------------

def transform_support_cmake(
    name: str,
) -> tuple[Path, str]:

    path = support_cmake_path()
    text = read_lf(path)

    start, end, block = find_cmake_target(
        text,
        name,
        path,
    )

    old = "libc.include.llvm-libc-types.float128"
    new = "libc.src.__support.FPUtil.float128"

    require(block, old, path)

    block = replace_once(
        block,
        old,
        new,
        path,
    )

    text = text[:start] + block + text[end:]

    return path, text


# ---------------------------------------------------------------------------
# 6. libc/src/math/generic/CMakeLists.txt
# ---------------------------------------------------------------------------

def transform_generic_cmake(
    name: str,
) -> tuple[Path, str]:

    path = generic_cmake_path()
    text = read_lf(path)

    start, end, block = find_cmake_target(
        text,
        name,
        path,
    )

    dependency = (
        "libc.src.__support.CPP.bit"
    )

    if dependency not in block:
        depends = "  DEPENDS\n"

        require(block, depends, path)

        block = replace_once(
            block,
            depends,
            depends
            + f"    {dependency}\n",
            path,
        )

    text = text[:start] + block + text[end:]

    return path, text


# ---------------------------------------------------------------------------
# 7. test/src/math/smoke/CMakeLists.txt
# ---------------------------------------------------------------------------

def transform_smoke_cmake(
    name: str,
) -> tuple[Path, str]:

    path = smoke_cmake_path()
    text = read_lf(path)

    target = f"{name}_test"

    start, end, block = find_cmake_target(
        text,
        target,
        path,
    )

    dependency = (
        "libc.src.__support.FPUtil.float128"
    )

    if dependency not in block:
        depends = "  DEPENDS\n"

        require(block, depends, path)

        block = replace_once(
            block,
            depends,
            depends
            + f"    {dependency}\n",
            path,
        )

    text = text[:start] + block + text[end:]

    return path, text


# ---------------------------------------------------------------------------
# 8. test/src/math/smoke/{NAME}_test.cpp
# ---------------------------------------------------------------------------

def transform_smoke_test(
    name: str,
) -> tuple[Path, str]:

    path = smoke_test_path(name)
    text = read_lf(path)

    include = '#include "src/__support/FPUtil/float128.h"\n'

    # The test-utility header (e.g. "FMaxTest.h") stays first, matching the
    # upstream ceilf128 test; the float128 include follows it.
    if include not in text:
        includes = list(
            re.finditer(r'^#include "(?P<hdr>[^"]+)"\n', text, re.MULTILINE)
        )

        if not includes:
            raise MigrationError(
                f"{rel(path)}: include block not found."
            )

        first = includes[0]

        if "/" in first.group("hdr"):
            # No local test header; sort among the path-qualified includes.
            pos = first.start()
        else:
            pos = first.end()

        text = text[:pos] + include + text[pos:]

    alias = (
        "#ifndef LIBC_TYPES_HAS_NATIVE_FLOAT128\n"
        "using float128 = LIBC_NAMESPACE::fputil::Float128;\n"
        "#endif // LIBC_TYPES_HAS_NATIVE_FLOAT128\n"
    )

    if alias not in text:
        includes = list(
            re.finditer(r"^#include .*\n", text, re.MULTILINE)
        )

        if not includes:
            raise MigrationError(
                f"{rel(path)}: include block not found."
            )

        pos = includes[-1].end()

        text = text[:pos] + "\n" + alias + text[pos:]

    return path, collapse_blank_runs(text)


# ---------------------------------------------------------------------------
# 9a. shared_math_test.cpp
#
# This first implementation verifies the test exists but does not attempt
# to move semantic tests between sections automatically.
# ---------------------------------------------------------------------------

def move_into_emulated_block(
    text: str,
    name: str,
    path: Path,
    anchor: str,
) -> str:
    """Move the statement calling `name` into the emulated-Float128 block.

    The statement is located by the qualified call `shared::{name}(`, which
    cannot collide with a longer sibling: `shared::llroundf128(` does not
    contain `shared::roundf128(`.  A bare name search would match it, which is
    why 14 of the f128 functions need this form.

    Returns the text with the old statement removed and a `Float128`-spelled
    copy inserted after `anchor` (the corresponding ceilf128 line).
    """
    call = f"shared::{name}("

    # A statement may wrap across lines, e.g.
    #
    #   static_assert(float128(0.0) ==
    #                 LIBC_NAMESPACE::shared::fmaxf128(float128(0.0), ...));
    #
    # so the start is the end of the *previous* statement (or blank line),
    # not merely the newline before the call.  Scanning back only to the
    # call's own line would slice the statement in half.
    statements = []

    for match in re.finditer(re.escape(call), text):
        head = text.rfind(";", 0, match.start())
        blank = text.rfind("\n\n", 0, match.start())
        brace = text.rfind("{", 0, match.start())

        boundary = max(head, blank, brace)

        if boundary == -1:
            start = 0
        else:
            # Move past the delimiter to the first character of the
            # statement's own line.
            start = text.index("\n", boundary) + 1

        end = text.find(";", match.end())

        if end == -1:
            raise MigrationError(
                f"{rel(path)}: unterminated statement calling {name}."
            )

        statements.append((start, end + 1))

    if len(statements) != 1:
        raise MigrationError(
            f"{rel(path)}: expected exactly one statement calling "
            f"{call!r}, found {len(statements)}."
        )

    start, end = statements[0]
    statement = text[start:end]

    if "Float128(" in statement and "float128(" not in statement:
        # Already migrated.
        return text

    require(text, anchor, path)

    # Remove the original statement plus its trailing newline.
    tail = end + 1 if text[end:end + 1] == "\n" else end
    text = text[:start] + text[tail:]

    # Re-spell float128(...) as Float128(...) for the emulated block.
    migrated = statement.replace("float128(", "Float128(")

    # Join the wrapped continuation lines back into one, preserving the
    # statement's own leading indentation.
    indent = migrated[: len(migrated) - len(migrated.lstrip())]
    migrated = indent + re.sub(r"\s*\n\s*", " ", migrated).strip()

    anchor_end = text.index(anchor) + len(anchor)

    return text[:anchor_end] + "\n" + migrated + text[anchor_end:]


def transform_shared_test(
    name: str,
) -> tuple[Path, str]:

    path = shared_test_path()
    text = read_lf(path)

    anchor = (
        "  EXPECT_FP_EQ(Float128(0.0), "
        "LIBC_NAMESPACE::shared::ceilf128(Float128(0.0)));"
    )

    text = move_into_emulated_block(text, name, path, anchor)

    return path, text


# ---------------------------------------------------------------------------
# 9b. shared_math_constexpr_test.cpp
# ---------------------------------------------------------------------------

def transform_shared_constexpr_test(
    name: str,
) -> tuple[Path, str]:

    path = shared_constexpr_test_path()
    text = read_lf(path)

    anchor = (
        "static_assert(Float128(0.0) == "
        "LIBC_NAMESPACE::shared::ceilf128(Float128(0.0)));"
    )

    text = move_into_emulated_block(text, name, path, anchor)

    return path, text


# ---------------------------------------------------------------------------
# Entrypoint configuration transformation
# ---------------------------------------------------------------------------

def transform_entrypoint_config(
    name: str,
    base: str,
    relative: str,
) -> tuple[Path, str]:

    path = ROOT / relative
    text = read_lf(path)

    entry = f"libc.src.math.{name}"

    # ---------------------------------------------------------------
    # 1. Find the native Float128 guard, if this config has one.
    #
    # If NAME is inside it, remove NAME from that block.
    #
    # These are CMake files, so the guard is `if(LIBC_TYPES_HAS_NATIVE_
    # FLOAT128)` ... `endif()` -- not the C preprocessor `#ifdef`.  The
    # `^`-anchored endif() matches the block's own terminator rather than
    # a nested one.
    # ---------------------------------------------------------------

    native_guard_pattern = re.compile(
        r"(?ms)"
        r"^if\(LIBC_TYPES_HAS_NATIVE_FLOAT128\)"
        r".*?"
        r"^endif\(\)"
    )

    guard_match = native_guard_pattern.search(text)

    if guard_match:
        guard = guard_match.group(0)

        if entry in guard:
            # Drop the entry's line from the guarded block.  Match the full
            # entry name so `libc.src.math.roundf128` does not also strip
            # `libc.src.math.llroundf128`.
            kept = [
                line
                for line in guard.splitlines(keepends=True)
                if line.strip().lstrip("#").strip() != entry
            ]

            text = (
                text[:guard_match.start()]
                + "".join(kept)
                + text[guard_match.end():]
            )

    # ---------------------------------------------------------------
    # 2. If the entry is already present in the unguarded portion,
    #    there is nothing left to do.
    #
    # Checked against the text *outside* the guard, so an entry that is
    # still guarded does not suppress the insertion below.
    # ---------------------------------------------------------------

    guard_match = native_guard_pattern.search(text)

    outside = text

    if guard_match:
        outside = text[:guard_match.start()] + text[guard_match.end():]

    if any(
        line.strip().lstrip("#").strip() == entry
        for line in outside.splitlines()
    ):
        return path, text

    # ---------------------------------------------------------------
    # 3. Find the main TARGET_LIBM_ENTRYPOINTS block.
    # ---------------------------------------------------------------

    # CMake syntax is `set(TARGET_LIBM_ENTRYPOINTS`, with no `=`.
    target_pattern = re.compile(
        r"(?ms)"
        r"set\(TARGET_LIBM_ENTRYPOINTS"
        r".*?"
        r"\n\)"
    )

    target_match = target_pattern.search(text)

    if not target_match:
        raise MigrationError(
            f"{rel(path)}: TARGET_LIBM_ENTRYPOINTS block not found."
        )

    block = target_match.group(0)

    # ---------------------------------------------------------------
    # 4. Preferred placement:
    #
    #    Insert after libc.src.math.{BASE}f if that entry exists.
    #
    #    BUT it is optional.
    # ---------------------------------------------------------------

    base_entry = f"libc.src.math.{base}f"

    lines = block.splitlines(keepends=True)

    for i, line in enumerate(lines):
        if base_entry in line:

            stripped = line.lstrip()

            # Preserve commented-out entries, e.g. Darwin x86_64.
            prefix = ""

            if stripped.startswith("#"):
                prefix = "#"

            indent = line[:len(line) - len(stripped)]

            newline = "\n"

            if line.endswith("\r\n"):
                newline = "\r\n"

            new_line = (
                f"{indent}{prefix}{entry}{newline}"
            )

            lines.insert(i + 1, new_line)

            new_block = "".join(lines)

            text = (
                text[:target_match.start()]
                + new_block
                + text[target_match.end():]
            )

            return path, text

    # ---------------------------------------------------------------
    # 5. `libc.src.math.{BASE}f` does not exist in this config.
    #
    # Fall back to alphabetical placement among the existing
    # `libc.src.math.*` entries, which keeps the list sorted the way
    # upstream maintains it.
    # ---------------------------------------------------------------

    prefix_re = re.compile(r"^(\s*)(#?)(libc\.src\.math\.[A-Za-z0-9_]+)\s*$")

    insert_at = None
    indent = "    "
    prefix = ""

    for i, line in enumerate(lines):
        match = prefix_re.match(line.rstrip("\n"))

        if not match:
            continue

        indent, prefix, existing = match.groups()

        if existing > entry:
            insert_at = i
            break

        # Track the last math entry seen, so we can append after it.
        insert_at = i + 1

    if insert_at is None:
        raise MigrationError(
            f"{rel(path)}: no libc.src.math.* entries found to sort "
            "against in TARGET_LIBM_ENTRYPOINTS."
        )

    lines.insert(insert_at, f"{indent}{prefix}{entry}\n")

    text = (
        text[:target_match.start()]
        + "".join(lines)
        + text[target_match.end():]
    )

    return path, text
# ---------------------------------------------------------------------------
# Build all transformations in memory
# ---------------------------------------------------------------------------

def build_transformations(
    name: str,
) -> dict[Path, str]:

    transformations: dict[Path, str] = {}

    # Core files.
    path, text = transform_support_math(name)
    transformations[path] = text

    path, text = transform_shared_math(name)
    transformations[path] = text

    path, text = transform_entrypoint(name)
    transformations[path] = text

    path, text = transform_generic_cpp(name)
    transformations[path] = text

    # CMake.
    path, text = transform_support_cmake(name)
    transformations[path] = text

    path, text = transform_generic_cmake(name)
    transformations[path] = text

    path, text = transform_smoke_cmake(name)
    transformations[path] = text

    # Smoke test.
    path, text = transform_smoke_test(name)
    transformations[path] = text

    # Shared tests: move the assertion into the emulated-Float128 block.
    path, text = transform_shared_test(name)
    transformations[path] = text

    path, text = transform_shared_constexpr_test(name)
    transformations[path] = text

    # Entrypoint configs.
    base = name.removesuffix("f128")

    for relative in ENTRYPOINT_CONFIGS:
        path, text = transform_entrypoint_config(
            name,
            base,
            relative,
        )

        transformations[path] = text

    return transformations


# ---------------------------------------------------------------------------
# Git helpers
# ---------------------------------------------------------------------------

def git_changed_files() -> set[str]:
    result = subprocess.run(
        ["git", "diff", "--name-only"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
    )

    return {
        line.strip()
        for line in result.stdout.splitlines()
        if line.strip()
    }


# ---------------------------------------------------------------------------
# Post-transformation audits
# ---------------------------------------------------------------------------

def audit_no_native_guard(name: str) -> None:
    entry = f"libc.src.math.{name}"

    for relative in ENTRYPOINT_CONFIGS:
        path = ROOT / relative
        text = read_lf(path)

        if entry not in text:
            raise MigrationError(
                f"{rel(path)}: {entry} missing after transformation."
            )

        # CMake syntax, and the entry must be checked against the guard's
        # full extent: appearing *after* endif() is fine, appearing between
        # if(...) and endif() is not.
        guard_match = re.search(
            r"(?ms)^if\(LIBC_TYPES_HAS_NATIVE_FLOAT128\).*?^endif\(\)",
            text,
        )

        if guard_match and entry in guard_match.group(0):
            raise MigrationError(
                f"{rel(path)}: {entry} still appears inside the "
                "native Float128 guard."
            )

        # And it must actually be present in the unguarded portion.
        outside = text

        if guard_match:
            outside = (
                text[: guard_match.start()] + text[guard_match.end() :]
            )

        if not any(
            line.strip().lstrip("#").strip() == entry
            for line in outside.splitlines()
        ):
            raise MigrationError(
                f"{rel(path)}: {entry} was not added to the main "
                "TARGET_LIBM_ENTRYPOINTS list."
            )


def audit_line_endings(
    paths: set[Path],
) -> None:

    for path in paths:
        data = path.read_bytes()

        if b"\r\n" in data:
            raise MigrationError(
                f"{rel(path)}: CRLF detected."
            )


def audit_required_content(
    name: str,
    paths: set[Path],
) -> None:

    # Support header.
    path = support_math_path(name)
    text = read_lf(path)

    require(
        text,
        '#include "src/__support/FPUtil/float128.h"',
        path,
    )

    require(
        text,
        "using LIBC_NAMESPACE::fputil::Float128;",
        path,
    )

    # Signature must be Float128-typed, with any number of parameters.
    if not re.search(
        rf"Float128\s+{re.escape(name)}\s*\((?P<params>[^)]*)\)",
        text,
    ):
        raise MigrationError(
            f"{rel(path)}: signature was not converted to "
            f"'Float128 {name}(Float128 ...)'."
        )

    if re.search(r"\bfloat128\b", text):
        raise MigrationError(
            f"{rel(path)}: lowercase float128 still present after "
            "conversion."
        )

    if "LIBC_TYPES_HAS_NATIVE_FLOAT128" in text:
        raise MigrationError(
            f"{rel(path)}: native Float128 guard remains."
        )

    # Entrypoint.
    path = entrypoint_path(name)
    text = read_lf(path)

    require(
        text,
        '#include "src/__support/FPUtil/float128.h"',
        path,
    )

    require(
        text,
        "using float128 = LIBC_NAMESPACE::fputil::Float128;",
        path,
    )

    find_signature(text, name, path)

    # Generic implementation.
    path = generic_cpp_path(name)
    text = read_lf(path)

    require(
        text,
        '#include "src/__support/CPP/bit.h"',
        path,
    )

    require(
        text,
        "using LIBC_NAMESPACE::fputil::Float128;",
        path,
    )

    if not re.search(
        rf"cpp::bit_cast<float128>\(\s*math::{re.escape(name)}\(",
        text,
    ):
        raise MigrationError(
            f"{rel(path)}: call to math::{name} is not wrapped in "
            "cpp::bit_cast<float128>."
        )


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> int:

    parser = argparse.ArgumentParser(
        description=(
            "Automate the elementary LLVM libc f128 wrapper "
            "migration."
        )
    )

    parser.add_argument(
        "name",
        help="Function name, e.g. roundf128",
    )

    parser.add_argument(
        "--op",
        help=(
            "fputil operation, e.g. round.  Optional; when given, the "
            "support header is checked to actually call fputil::<op>."
        ),
    )

    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate and show files without modifying anything.",
    )

    args = parser.parse_args()

    try:
        validate_repository()
        validate_name(args.name)

        name = args.name

        print()
        print(f"LLVM root : {ROOT}")
        print(f"Function  : {name}")
        print(f"Operation : fputil::{args.op}")
        print()

        print("Checking applicability...")
        validate_applicability(name)
        print("  [OK] elementary f128 wrapper")

        if args.op:
            support_text = read_lf(support_math_path(name))
            require(
                support_text,
                f"fputil::{args.op}(",
                support_math_path(name),
            )
            print(f"  [OK] calls fputil::{args.op}")

        print()
        print("Preparing transformations...")

        transformations = build_transformations(name)

        print(
            f"  [OK] {len(transformations)} files prepared"
        )

        print()
        print("Files:")
        for path in sorted(transformations):
            print(f"  {rel(path)}")

        if args.dry_run:
            print()
            print("DRY RUN")
            print("No files were modified.")
            return 0

        print()
        print("Writing files...")

        for path, text in transformations.items():
            write_lf(path, text)

        print("  [OK] files written")

        print()
        print("Running post-transformation audits...")

        audit_required_content(
            name,
            set(transformations),
        )

        audit_no_native_guard(name)

        audit_line_endings(
            set(transformations)
        )

        print("  [OK] required content")
        print("  [OK] no native Float128 entrypoint guard")
        print("  [OK] LF line endings")

        print()
        print("Git status:")

        changed = git_changed_files()

        expected = {
            rel(path)
            for path in transformations
        }

        unexpected = changed - expected

        if unexpected:
            print()
            print(
                "WARNING: git has additional changed files "
                "outside this migration:"
            )

            for path in sorted(unexpected):
                print(f"  {path}")

        else:
            print("  [OK] no unexpected changed files")

        print()
        print(
            f"Migration of {name} completed successfully."
        )

        print()
        print(
            "NOTE: run clang-format and build before committing:\n"
            f"  ninja libc.src.math.{name} "
            f"libc.test.src.math.smoke.{name}_test.__unit__"
        )

        return 0

    except MigrationError as exc:
        print()
        print("ERROR:")
        print(exc)
        print()
        print(
            "The migration was aborted before writing files."
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())