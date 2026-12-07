"""Test package marker.

Required, not incidental: `python3 -m unittest discover -s tests -t .` raises
`ImportError: Start directory is not importable` on Python 3.11+ without it. Found by W1-E
during wave 1, when it blocked the definition-of-done check for every builder at once.
"""
