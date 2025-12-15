import sys
import os

print(f"Executable: {sys.executable}")
print(f"Path: {sys.path}")
try:
    import py_clob_client
    print(f"py_clob_client: {py_clob_client.__file__}")
except ImportError as e:
    print(f"ImportError: {e}")

try:
    from py_clob_client.client import ClobClient
    print("ClobClient imported successfully")
except ImportError as e:
    print(f"ClobClient Import Error: {e}")
