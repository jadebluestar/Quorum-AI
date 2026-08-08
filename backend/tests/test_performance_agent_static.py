from app.agents.performance_agent import PerformanceAgentV0

# W06 deliverable: N+1 detector tested on 3 synthetic Django views + 1 clean view.
DJANGO_VIEW_N_PLUS_ONE_GET = """
def order_summaries(order_ids):
    summaries = []
    for order_id in order_ids:
        order = Order.objects.get(id=order_id)
        summaries.append(order.total)
    return summaries
"""

DJANGO_VIEW_N_PLUS_ONE_FILTER = """
def comments_for_posts(post_ids):
    result = {}
    for post_id in post_ids:
        result[post_id] = Comment.objects.filter(post_id=post_id)
    return result
"""

DJANGO_VIEW_N_PLUS_ONE_RELATED = """
def author_names(book_ids):
    names = []
    for book_id in book_ids:
        book = Book.objects.get(id=book_id)
        names.append(book.author.name)
    return names
"""

DJANGO_VIEW_CLEAN = """
def list_users(request):
    users = User.objects.all()
    return render(request, "users.html", {"users": users})
"""


def _context(file_path: str, source: str) -> dict:
    return {
        "file_path": file_path,
        "surrounding_context": source,
        "surrounding_context_start_line": 1,
        "changed_lines": [2],
        "patch_text": "",
        "ast_annotations": [],
    }


def test_n_plus_one_detector_flags_three_django_views():
    agent = PerformanceAgentV0()
    for name, source in [
        ("get.py", DJANGO_VIEW_N_PLUS_ONE_GET),
        ("filter.py", DJANGO_VIEW_N_PLUS_ONE_FILTER),
        ("related.py", DJANGO_VIEW_N_PLUS_ONE_RELATED),
    ]:
        findings = agent.run_static_stage(_context(name, source))
        assert any(f.title == "n plus one query" for f in findings), f"{name} should be flagged"


def test_n_plus_one_detector_does_not_flag_clean_view():
    agent = PerformanceAgentV0()
    findings = agent.run_static_stage(_context("clean.py", DJANGO_VIEW_CLEAN))

    assert not any(f.title == "n plus one query" for f in findings)


def test_static_stage_findings_have_impact_score_not_cvss():
    agent = PerformanceAgentV0()
    findings = agent.run_static_stage(_context("get.py", DJANGO_VIEW_N_PLUS_ONE_GET))

    assert len(findings) >= 1
    for finding in findings:
        assert finding.agent_name == "performance"
        assert finding.category == "PERFORMANCE"
        assert finding.impact_score is not None
        assert finding.cvss_score is None


def test_high_complexity_function_is_flagged():
    source = (
        "def classify(x):\n"
        + "".join(f"    if x == {i}:\n        return {i}\n" for i in range(15))
        + "    return -1\n"
    )
    agent = PerformanceAgentV0()
    findings = agent.run_static_stage(_context("complex.py", source))

    assert any("complexity" in f.title.lower() for f in findings)


def test_clean_simple_snippet_has_no_findings():
    agent = PerformanceAgentV0()
    findings = agent.run_static_stage(_context("clean.py", "def add(a, b):\n    return a + b\n"))

    assert findings == []
