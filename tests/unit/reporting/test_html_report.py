from datetime import UTC, datetime
from html.parser import HTMLParser

from evalsentry.assertions import AssertionResult
from evalsentry.compare import compare_runs
from evalsentry.models import RunResult, SampleResult, TestResult, TestStatus
from evalsentry.reporting import comparison_to_html

T0 = datetime(2026, 1, 1, tzinfo=UTC)
INJECTION = "<script>alert('x')</script>"


def _result(test_id: str, passed: bool, message: str = "") -> TestResult:
    samples = tuple(
        SampleResult(
            status=TestStatus.PASSED if passed else TestStatus.FAILED,
            assertions=(AssertionResult(type="llm_judge", passed=passed, message=message),),
        )
        for _ in range(5)
    )
    status = TestStatus.PASSED if passed else TestStatus.FAILED
    return TestResult(suite="bot", test_id=test_id, status=status, samples=samples)


def _html(*, regress: bool) -> str:
    base = RunResult(
        run_id="base",
        started_at=T0,
        finished_at=T0,
        results=(_result("refund", True), _result("stable", True)),
    )
    head = RunResult(
        run_id="head",
        started_at=T0,
        finished_at=T0,
        results=(_result("refund", not regress, f"2/5: {INJECTION}"), _result("stable", True)),
    )
    return comparison_to_html(compare_runs(base, head))


class _Collector(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tags: list[str] = []
        self.text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append(tag)

    def handle_data(self, data: str) -> None:
        self.text.append(data)


def _parse(html: str) -> _Collector:
    parser = _Collector()
    parser.feed(html)
    return parser


def test_report_shows_regression_with_head_judge_reasoning() -> None:
    parsed = _parse(_html(regress=True))

    text = " ".join(parsed.text)
    assert "Regressions detected" in text
    assert "bot/refund" in text
    assert "llm_judge: 2/5:" in text
    assert "1 unchanged tests" in text  # collapsed into <details>


def test_untrusted_text_is_escaped_and_report_is_self_contained() -> None:
    html = _html(regress=True)
    parsed = _parse(html)

    assert INJECTION not in html
    assert INJECTION in "".join(parsed.text)  # shown as text, not executed
    assert "script" not in parsed.tags
    assert not {"link", "img", "iframe"} & set(parsed.tags)


def test_clean_comparison_headline() -> None:
    assert "No significant regressions" in _html(regress=False)
