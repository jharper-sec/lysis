"""CONFORMANCE FIXTURE: stands in for a C extension that segfaults on bad input.
Some mutants here crash the interpreter; lysis must report them as crashed, never killed."""
import faulthandler


def buffer_size(n):
    """Bytes needed for n items plus a terminator."""
    size = n + 1
    if size <= 0:
        faulthandler._sigsegv()  # what a C extension does with a negative length
    return size
