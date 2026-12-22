"""API call counter: every Clappia request counts, and every Clappia command prints the run total. Offline."""
import pytest

from stagegate import clappia
from stagegate.clappia import ClappiaClient, ClappiaError, Config, PAGE_SIZE, call_count, reset_call_count
from stagegate.cli import main as cli_main

CFG = Config(api_key="k", user_email="u@x")
LINE = "Clappia API calls this run: "


class Pages:
    """getSubmissions answered in pages of PAGE_SIZE; create/edit answered; paths in `fail` raise."""
    def __init__(self, total=0, fail=()):
        self.total, self.fail, self.sent = total, set(fail), 0

    def __call__(self, url, headers, body, timeout):
        self.sent += 1
        path = url.rsplit("/submissions", 1)[1]
        if path in self.fail:
            raise ClappiaError(f"HTTP 400 on {path}")
        if path == "/getSubmissions":
            start = int(body.get("lastSubmissionId") or 0)
            n = min(PAGE_SIZE, self.total - start)
            return {"submissions": [{"submissionId": str(start + i + 1), "submissionFieldValues": {}}
                                    for i in range(n)], "lastSubmissionId": str(start + n) if n else None}
        return {"submissionId": "S1"}


def test_every_request_counts_pages_writes_and_failures():
    reset_call_count()
    t = Pages(total=2 * PAGE_SIZE + 5, fail={"/edit"})
    c = ClappiaClient(CFG, transport=t)
    assert len(c.get_submissions("APP")) == 2 * PAGE_SIZE + 5     # 3 pages = 3 calls
    c.create_submission("APP", {"a": "1"})
    with pytest.raises(ClappiaError):
        c.edit_submission("APP", "S1", {"a": "2"})                   # a failed request still spent quota
    assert c.calls == call_count() == t.sent == 5


def test_count_is_per_run_and_shared_by_clients():
    reset_call_count()
    ClappiaClient(CFG, transport=Pages()).get_submissions("A")
    ClappiaClient(CFG, transport=Pages()).get_submissions("B")
    assert call_count() == 2
    reset_call_count()
    assert call_count() == 0


def fake_run(n, boom=False):
    def run(*args, **kw):
        c = ClappiaClient(CFG, transport=Pages())
        for _ in range(n):
            c.get_submissions("APP")
        if boom:
            raise RuntimeError("crashed mid-run")
        return 0
    return run


@pytest.mark.parametrize("argv,target", [
    (["baseline", "--profile", "crams"], "stagegate.baseline.run_baseline"),               # dry run (default)
    (["baseline", "--profile", "crams", "--live"], "stagegate.baseline.run_baseline"),
    (["status", "--profile", "crams", "--project", "O459E6", "--dry-run"], "stagegate.crams.run_status"),
    (["inject", "--profile", "crams", "--project", "O459E6"], "stagegate.crams.run_inject"),
    (["open-gate", "--project", "FX-1", "--gate", "G2", "--dry-run"], "stagegate.opengate.run_open_gate"),
    (["status", "--project", "FX-1"], "stagegate.status.run_status")])
def test_every_clappia_command_prints_its_total_last(monkeypatch, capsys, argv, target):
    clappia._calls = 99                                             # a previous run in the same process
    monkeypatch.setattr(target, fake_run(3))
    assert cli_main(argv) == 0
    assert capsys.readouterr().out.splitlines()[-1] == LINE + "3 (reads 3, writes 0)"


def test_zero_calls_is_printed_too(monkeypatch, capsys):
    monkeypatch.setattr("stagegate.baseline.run_baseline", fake_run(0))
    cli_main(["baseline", "--profile", "crams", "--dry-run"])
    assert capsys.readouterr().out.splitlines()[-1] == LINE + "0 (reads 0, writes 0)"


def test_printed_even_when_the_command_crashes(monkeypatch, capsys):
    monkeypatch.setattr("stagegate.baseline.run_baseline", fake_run(2, boom=True))
    with pytest.raises(RuntimeError):
        cli_main(["baseline", "--profile", "crams", "--live"])
    assert capsys.readouterr().out.splitlines()[-1] == LINE + "2 (reads 2, writes 0)"


def test_preview_is_offline_and_prints_no_count(capsys):
    from pathlib import Path
    fx = Path(__file__).resolve().parent.parent / "fixtures" / "FX-1.json"
    assert cli_main(["preview", str(fx)]) == 0
    assert LINE not in capsys.readouterr().out
