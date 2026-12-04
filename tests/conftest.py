"""Default to a headless Qt test session; an explicit display setting wins."""
import os

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
os.environ.setdefault('PYTHONDONTWRITEBYTECODE', '1')
