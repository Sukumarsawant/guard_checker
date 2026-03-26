import re #regex
import sys
import os

def check_header_guard(file):
    stack = []
    issues = []

    with open(file, encoding="utf-8", errors="ignore") as f:
        lines = f.readlines()

    for i, line in enumerate(lines, 1):
        line = line.strip()

        if re.match(r'#if(n?def)?\b', line):
            stack.append((line, i))

        elif line.startswith("#endif"):
            if not stack:
                issues.append(f"Extra endif")
            else:
                stack.pop()

    for guard, line_num in stack:
        issues.append(f"Unclosed guard")

    return issues

def check_header_guard_strict(file):
    with open(file, encoding="utf-8", errors="ignore") as f:
        content = f.read()

    ifndef = re.search(r'#ifndef\s+(LLVM_LIBC_\w+)', content)
    define = re.search(r'#define\s+(LLVM_LIBC_\w+)', content)
    endif  = re.findall(r'#endif\s*//\s*(LLVM_LIBC_\w+)', content)

    issues = []

    if ifndef and define:
        if ifndef.group(1) != define.group(1):
            issues.append("Header guard mismatch (#ifndef != #define)")

    if ifndef and endif:
        if ifndef.group(1) != endif[-1]:
            issues.append(
                f"Header guard mismatch: {ifndef.group(1)} != {endif[-1]}"
            )

    return issues

def scan_file(file):
    issues = check_header_guard(file)
    issues += check_header_guard_strict(file)
    if issues:
        print(f"\nFile: {file}")
        for issue in issues:
            print(f"{issue}")

def scan_folder(folder):
    for root, _, files in os.walk(folder):
        for file in files:
            if file.endswith((".cpp", ".h")):
                scan_file(os.path.join(root, file))

if __name__ == "__main__":
    path = sys.argv[1]
    if os.path.isfile(path):
        scan_file(path)
    else:
        scan_folder(path)
