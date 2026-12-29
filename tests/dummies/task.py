import sys

for n in range(int(sys.argv[2]) if len(sys.argv) > 2 and sys.argv[2].isdigit() else 1):
    print(f"Line {n} " + "x" * 200)
print("Arguments", sys.argv[1:])
sys.exit(int(sys.argv[1]))
