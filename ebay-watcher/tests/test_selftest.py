from ebaywatch import cli
from ebaywatch.selftest import run_selftest


async def test_selftest_all_checks_pass():
    reports = []
    ok = await run_selftest(lambda passed, title, detail: reports.append((passed, title)))
    assert ok, [r for r in reports if not r[0]]
    assert len(reports) == 10 and all(p for p, _ in reports)


def test_selftest_command(capsys):
    assert cli.main(["selftest"]) == 0
    assert "Tout fonctionne" in capsys.readouterr().out
