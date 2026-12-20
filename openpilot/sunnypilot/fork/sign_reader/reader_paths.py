"""Where the sign reader keeps its files (shared by reader.py and the driving screen)."""
import os

STATE_PATH = os.environ.get("FORK_SIGN_READER_STATE", "/dev/shm/fork_sign_reader.json")
LOG_DIR = os.environ.get("FORK_SIGN_READER_LOG_DIR", "/data/media/0/fork_sign_reader")
