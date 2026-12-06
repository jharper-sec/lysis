"""PROTOTYPE: the private mutant-selection channel (VER-6) and activation evidence (VER-5).

The one SWITCH object is embedded directly in the instrumented code's co_consts. Tests
cannot reach it by name, and clearing os.environ / sys.argv does not affect it.
"""


class Switch:
    __slots__ = ("id", "hits")

    def __init__(self):
        self.id = ""     # "" = no mutant active; a str = active mutant id; a Recorder = coverage mode
        self.hits = {}   # mutant id -> times the mutated expression actually executed

    def hit(self, mid):
        self.hits[mid] = self.hits.get(mid, 0) + 1
        return True


class Recorder:
    """Coverage mode: put in SWITCH.id. Every `SWITCH.id == mid` guard calls __eq__, which
    records that the mutation point was reached and returns False (original code runs).
    Gives exact per-test mutant reachability from the same instrumented code, no tracer."""
    __slots__ = ("reached",)

    def __init__(self):
        self.reached = set()

    def __eq__(self, mid):
        self.reached.add(mid)
        return False

    __hash__ = None


SWITCH = Switch()
