from app.services.perf_ast_visitor import analyze_performance_patterns

NESTED_LOOP = """
def f(items):
    total = 0
    for i in items:
        for j in items:
            total += i * j
    return total
"""

LIST_COMP_IN_LOOP = """
def f(rows):
    out = []
    for row in rows:
        squares = [x * x for x in row]
        out.append(sum(squares))
    return out
"""

WHILE_RECOMPUTE = """
def process(queue):
    while len(queue) > 0:
        queue.pop()
"""

N_PLUS_ONE_DJANGO = """
def get_names(user_ids):
    names = []
    for uid in user_ids:
        user = User.objects.get(id=uid)
        names.append(user.name)
    return names
"""

BLOCKING_CALL_IN_ASYNC = """
import time

async def handler(req):
    time.sleep(1)
    return req
"""

CLEAN_DJANGO_VIEW = """
def list_users(request):
    users = User.objects.all()
    return render(request, "users.html", {"users": users})
"""


def _kinds(source: str) -> list[str]:
    return [issue.kind for issue in analyze_performance_patterns(source)]


def test_detects_nested_loop():
    assert "nested_loop" in _kinds(NESTED_LOOP)


def test_detects_list_comp_in_loop():
    assert "list_comp_in_loop" in _kinds(LIST_COMP_IN_LOOP)


def test_detects_recomputed_while_condition():
    assert "recomputed_loop_condition" in _kinds(WHILE_RECOMPUTE)


def test_detects_n_plus_one_query():
    assert "n_plus_one_query" in _kinds(N_PLUS_ONE_DJANGO)


def test_detects_blocking_call_in_async():
    assert "blocking_call_in_async" in _kinds(BLOCKING_CALL_IN_ASYNC)


def test_clean_django_view_has_no_n_plus_one():
    assert _kinds(CLEAN_DJANGO_VIEW) == []


def test_invalid_syntax_returns_empty_list():
    assert analyze_performance_patterns("def broken(:\n") == []


def test_single_loop_without_nesting_is_not_flagged():
    source = "def f(items):\n    for i in items:\n        print(i)\n"
    assert "nested_loop" not in _kinds(source)


def test_orm_call_outside_loop_is_not_flagged():
    source = "def f(uid):\n    return User.objects.get(id=uid)\n"
    assert "n_plus_one_query" not in _kinds(source)
