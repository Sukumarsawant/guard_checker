import sys
import re

def fix_block(block_lines):
    fixed = []
    fixed.append("add_fp_unittest(\n")

    i = 1
    n = len(block_lines)

    while i < n:
        line = block_lines[i].strip()

        if line == ")":
            fixed.append(")\n")
            break

        # Field line (e.g., NEED_MPFR, SRCS, DEPENDS, etc.)
        fixed.append(f"  {line}\n")
        i += 1

        # Handle sub-values (indented lines)
        while i < n:
            next_line = block_lines[i].strip()

            if next_line == ")" or re.match(r'^[A-Z_]+$', next_line):
                break

            fixed.append(f"    {next_line}\n")
            i += 1

    return fixed


def process_file(path):
    with open(path, "r") as f:
        lines = f.readlines()

    result = []
    i = 0
    n = len(lines)

    while i < n:
        line = lines[i]

        if line.strip().startswith("add_fp_unittest("):
            block = [line]
            i += 1

            # collect full block
            while i < n:
                block.append(lines[i])
                if lines[i].strip() == ")":
                    break
                i += 1

            fixed_block = fix_block(block)
            result.extend(fixed_block)
        else:
            # remove trailing whitespace globally
            result.append(line.rstrip() + "\n")

        i += 1

    with open(path, "w") as f:
        f.writelines(result)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python fix_cmake_indent.py <file1> <file2> ...")
        sys.exit(1)

    for file in sys.argv[1:]:
        process_file(file)
        print(f"Fixed: {file}")