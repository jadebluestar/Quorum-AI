from app.agents.quality_agent import CodeQualityAgent

DANGEROUS_DEFAULT_SOURCE = "def append_item(item, items=[]):\n    items.append(item)\n    return items\n"

CLONE_SOURCE = """def process_order(order):
    total = 0
    for item in order.items:
        total += item.price * item.quantity
    tax = total * 0.08
    shipping = 5.99
    if total > 50:
        shipping = 0
    return total + tax + shipping


def process_invoice(invoice):
    total = 0
    for item in invoice.items:
        total += item.price * item.quantity
    tax = total * 0.08
    shipping = 5.99
    if total > 50:
        shipping = 0
    return total + tax + shipping
"""

GOD_CLASS_SOURCE = "class Manager:\n" + "".join(
    f"    def method_{i}(self):\n        self.attr_{i} = {i}\n        return self.attr_{i}\n" for i in range(18)
)

CLEAN_SOURCE = "def add(a, b):\n    return a + b\n"


def _context(file_path: str, source: str) -> dict:
    return {
        "file_path": file_path,
        "surrounding_context": source,
        "surrounding_context_start_line": 1,
        "changed_lines": [1],
        "patch_text": "",
        "ast_annotations": [],
    }


def test_flags_pylint_finding():
    agent = CodeQualityAgent()
    findings = agent.run_static_stage(_context("sample.py", DANGEROUS_DEFAULT_SOURCE))

    assert any(f.title == "dangerous-default-value" for f in findings)


def test_flags_duplicated_code_block():
    agent = CodeQualityAgent()
    findings = agent.run_static_stage(_context("sample.py", CLONE_SOURCE))

    assert any(f.title == "duplicated code block" for f in findings)


def test_flags_god_class():
    agent = CodeQualityAgent()
    findings = agent.run_static_stage(_context("sample.py", GOD_CLASS_SOURCE))

    assert any(f.title == "god class" for f in findings)


def test_static_findings_have_impact_score_not_cvss():
    agent = CodeQualityAgent()
    findings = agent.run_static_stage(_context("sample.py", GOD_CLASS_SOURCE))

    assert len(findings) >= 1
    for finding in findings:
        assert finding.agent_name == "quality"
        assert finding.category == "QUALITY"
        assert finding.impact_score is not None
        assert finding.cvss_score is None


def test_clean_snippet_has_no_findings():
    agent = CodeQualityAgent()
    findings = agent.run_static_stage(_context("clean.py", CLEAN_SOURCE))

    assert findings == []
