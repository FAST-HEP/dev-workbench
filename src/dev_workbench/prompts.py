"""Terminal input for explicit key choices and free-form text."""

import os
import sys
import termios
import tty
from typing import TextIO


def read_choice(fd: int, output: TextIO, message: str, keys: str, default: str) -> str:
    settings = termios.tcgetattr(fd)
    choice = ""
    try:
        tty.setcbreak(fd)
        print(message, end="", file=output, flush=True)
        while True:
            key = os.read(fd, 1)
            if key in {b"", b"\x04"}:
                raise EOFError
            if key in {b"\n", b"\r"}:
                choice = default
                return choice
            if key == b"\x1b":
                # Discard the rest of a terminal escape sequence.
                termios.tcflush(fd, termios.TCIFLUSH)
                continue
            answer = key.decode("ascii", errors="ignore").lower()
            if answer and answer in keys:
                choice = answer
                return choice
    finally:
        # Discard buffered input so a distinct confirmation needs a new key.
        termios.tcsetattr(fd, termios.TCSAFLUSH, settings)
        print(choice, file=output, flush=True)


def ask(message: str, json_output: bool, *, keys: str = "", default: str = "") -> str:
    if keys:
        try:
            fd = sys.stdin.fileno()
        except (OSError, ValueError):
            fd = -1
        if os.isatty(fd):
            output = sys.stderr if json_output else sys.stdout
            return read_choice(fd, output, message, keys, default)

    while True:
        if json_output:
            print(message, end="", file=sys.stderr, flush=True)
        answer = input("" if json_output else message)
        if not keys:
            return answer
        answer = answer.strip().lower()
        if not answer:
            return default
        if len(answer) == 1 and answer in keys:
            return answer
