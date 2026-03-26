# guard_checker
This script helps in determining wrong guards, etc in a file

How to use ? 

## Run 
```
python check_headers.py <file path or the whole folder path>
```

## What it does 
- Checks for any comment/guard mismatch for the file or all the files in folder

## what it does not do
- Cannot check if a #endif is missing or not\

## How it does it
- Just like a normal parenthesis check problem, it uses a stack to store the last ifdef and then match it with endif and pop if matched.