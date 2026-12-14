from robocoder.cli import main
from robocoder.tasks import TASKS, TIERS, ladder, tier_rank


def test_every_task_uses_a_known_tier() -> None:
    assert all(t.difficulty in TIERS for t in TASKS.values())


def test_ladder_is_sorted_by_tier_and_complete() -> None:
    ranks = [tier_rank(t.difficulty) for t in ladder()]
    assert ranks == sorted(ranks)
    assert {t.name for t in ladder()} == set(TASKS)
    assert ladder()[0].difficulty == "easy" and ladder()[-1].name == "acrobot_swingup"


def test_unknown_tier_sorts_last() -> None:
    assert tier_rank("nonsense") == len(TIERS)


def test_list_prints_rank_name_tier(capsys) -> None:
    assert main(["list"]) == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == len(TASKS)
    first = lines[0].split()
    assert first[0] == "1" and first[1] == "cartpole_balance" and first[2] == "easy"
    assert [int(l.split()[0]) for l in lines] == sorted(int(l.split()[0]) for l in lines)
