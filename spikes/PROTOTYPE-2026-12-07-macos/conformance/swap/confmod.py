"""PROTOTYPE conformance module: every way a function body can be held alive (INS-1/3/4, INS-6).

Each case_* function exercises one shape and returns a plain value; run_conformance.py runs every case
for every mutant of this module under inline guards and under code swapping and compares.
"""
import asyncio
import contextlib
import dataclasses
import enum
import functools
import types


# 1. top-level function
def add(a, b):
    return a + b


def case_toplevel():
    return add(2, 3)


# 2. method / staticmethod / classmethod / property
class Box:
    def __init__(self, v):
        self.v = v

    def grow(self, n):
        return self.v * n

    @staticmethod
    def half(x):
        return x / 2

    @classmethod
    def make(cls, v):
        return cls(v - 1)

    @property
    def big(self):
        return self.v > 10


def case_methods():
    b = Box.make(12)
    return (b.grow(3), Box.half(9), b.big)


# 3. decorator wrapper created at import time (closure, functools.wraps)
CALLS = {"n": 0}


def counted(f):
    @functools.wraps(f)
    def wrapper(*a, **k):
        CALLS["n"] += 1
        return f(*a, **k)
    return wrapper


@counted
def twice(x):
    return x * 2


def case_import_time_wrapper():
    before = CALLS["n"]
    r = twice(4)
    return (r, CALLS["n"] - before)


# 4. closure created per call  5. closure created at import and stored
def make_adder(n):
    def adder(x):
        return x + n
    return adder


ADD3 = make_adder(3)


def case_closure_per_call():
    return make_adder(2)(5)


def case_closure_at_import():
    return ADD3(10)


# 6. lambda in a registry
OPS = {"inc": lambda x: x + 1, "neg": lambda x: -x}


def case_lambda_registry():
    return (OPS["inc"](1), OPS["neg"](4))


# 7. generator with `yield from` return value
def inner_gen():
    yield 1
    yield 2
    return 30


def outer_gen():
    r = yield from inner_gen()
    yield r + 1


def case_generator():
    return list(outer_gen())


# 8. generator expression / 9. comprehension
def total(xs):
    return sum(x * 2 for x in xs) + len([y for y in xs if y > 1])


def case_genexpr_comp():
    return total([1, 2, 3])


# 10. async function / async generator with aclose
async def afunc(x):
    await asyncio.sleep(0)
    return x - 1


async def agen():
    try:
        yield 1
        yield 2
    finally:
        CALLS["agen_closed"] = CALLS.get("agen_closed", 0) + 1


async def _drive():
    r = await afunc(5)
    g = agen()
    first = await g.__anext__()
    await g.aclose()
    return (r, first)


def case_async():
    return asyncio.run(_drive())


# 11. contextmanager (generator wrapped at import)
@contextlib.contextmanager
def scaled(k):
    yield k * 10


def case_contextmanager():
    with scaled(2) as v:
        return v


# 12. lru_cache: results cached across mutants (both modes alike)
@functools.lru_cache(maxsize=None)
def cached_square(x):
    return x * x


def case_lru_cache():
    return cached_square(7)


# 13. singledispatch
@functools.singledispatch
def describe(x):
    return 0


@describe.register
def _(x: int):
    return x + 100


def case_singledispatch():
    return describe(1)


# 14. partial  15. identity in a registry
PART = functools.partial(add, 10)
REGISTRY = [add, twice, ADD3]


def case_partial_identity():
    return (PART(1), REGISTRY[0] is add, REGISTRY[1] is twice)


# 16. dataclass __post_init__ and enum method
@dataclasses.dataclass
class Point:
    x: int
    y: int = 0

    def __post_init__(self):
        self.y = self.x + 1


class Color(enum.Enum):
    RED = 1
    BLUE = 2

    def shade(self):
        return self.value * 3


def case_dataclass_enum():
    return (Point(4).y, Color.BLUE.shade())


# 17. long-lived generator created at import (before any mutant): swapping cannot reach its frame
def counter():
    i = 0
    while True:
        i += 1
        yield i


COUNTER = counter()


def case_preexisting_generator():
    a = next(COUNTER)
    b = next(COUNTER)
    return b - a


# 18. closure created WHILE a mutant is active and kept (lazily built global state)
LAZY = {}


def make_scaler(k):
    def scale(x):
        return x * k
    return scale


def get_scaler():
    if "s" not in LAZY:
        LAZY["s"] = make_scaler(3)
    return LAZY["s"]


def case_lazy_state():
    return get_scaler()(2)


# 19. decorator that rebuilds the function from its code (same code object) and one that rewrites the code
def rebuild(f):
    return types.FunctionType(f.__code__, f.__globals__, f.__name__, f.__defaults__, f.__closure__)


def rewrite(f):
    f.__code__ = f.__code__.replace(co_name=f.__code__.co_name + "_rw")
    return f


@rebuild
def rebuilt(x):
    return x + 7


@rewrite
def rewritten(x):
    return x + 8


def case_rebuilt_rewritten():
    return (rebuilt(1), rewritten(1))


# 20. recursion through the global name
def fact(n):
    return 1 if n <= 1 else n * fact(n - 1)


def case_recursion():
    return fact(5)


# 21. annotations (PEP 649 on 3.14: __annotate__ is its own code object)
def annotated(x: int, y: "Box" = None) -> int:
    return x + 2


def case_annotations():
    import inspect
    return (annotated(1), sorted(inspect.get_annotations(annotated)))


CASES = [v for k, v in sorted(globals().items()) if k.startswith("case_")]
