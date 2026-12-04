#!/usr/bin/env python
with open('database/db.py', 'r') as f:
    content = f.read()

# Replace the DB_PATH configuration to use environment variable
old_db_path = 'DB_PATH = Path(__file__).resolve().parent / "traffic.db"'
new_db_path = '''DB_PATH = Path(os.environ.get("DATABASE_URL", Path(__file__).resolve().parent / "database" / "traffic.db"))\n\n# Ensure the database directory exists\nimport os\n_db_dir = os.path.dirname(DB_PATH)\nif _db_dir and not os.path.exists(_db_dir):\n    os.makedirs(_db_dir, exist_ok=True)'''

if old_db_path in content:
    content = content.replace(old_db_path, new_db_path)
    print("Updated DB_PATH configuration")
else:
    print("Could not find DB_PATH line - checking alternatives")
    # Try alternative
    old_db_path2 = 'DB_PATH = Path(__file__).resolve().parent / "traffic.db"'
    # This might be on a different line
    lines = content.split('\n')
    for i, line in enumerate(lines):
        if 'DB_PATH' in line and 'traffic.db' in line:
            print(f"Line {i+1}: {line}")
            # Replace this line
            lines[i] = new_db_path
            content = '\n'.join(lines)
            with open('database/db.py', 'w') as f:
                f.write(content)
            print("Updated DB_PATH via alternative method")
            break

# Write back if changed
if 'content' in dir() and old_db_path in content.replace(old_db_path, new_db_path if old_db_path in content else ''):
    with open('database/db.py', 'w') as f:
        f.write(content)
    print("DB.py updated successfully")