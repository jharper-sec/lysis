"""PROTOTYPE conformance module: `match` literal patterns (COV-1). Kept apart from confmod because the
inline-guard instrumenter cannot put a guard in a pattern: compile fails and the whole module would run
uninstrumented."""


def kind(x):
    match x:
        case 0:
            return "zero"
        case [1, y]:
            return y * 2
        case _:
            return "other"


def case_match():
    return (kind(0), kind([1, 5]), kind(1))


CASES = [case_match]
