import os, sys

# Some tests check the run-by-hand harnesses in tools/ (compare.py), which import their siblings by name.
sys.path.insert(1, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
