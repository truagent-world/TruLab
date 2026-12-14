"""Run portable checks without real models or private trace fixtures."""
from pathlib import Path
import subprocess
import sys
root = Path(__file__).resolve().parent
for script in ('test-library.js', 'test-trace-examples.js', 'test-model.js', 'test-links.js', 'test-context-whitespace.js', 'test-readable.js', 'test-panels.js', 'test-maze.js', 'test-navigation.js', 'test-no-arrows.js', 'test-migration.js', 'test-integrity.js', 'test-v3-flat.js'):
    subprocess.run(['node', str(root / script)], check=True)
subprocess.run([sys.executable, '-m', 'unittest', 'discover', '-s', str(root), '-p', 'test_*.py', '-v'], check=True)
