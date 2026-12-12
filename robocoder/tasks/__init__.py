from robocoder.tasks.arm_reach.task import TASK as ARM_REACH
from robocoder.tasks.cartpole_balance.task import TASK as CARTPOLE_BALANCE
from robocoder.types import TaskSpec

TASKS: dict[str, TaskSpec] = {t.name: t for t in (CARTPOLE_BALANCE, ARM_REACH)}


def get_task(name: str) -> TaskSpec:
    if name not in TASKS:
        raise KeyError(f"unknown task {name!r}; available: {', '.join(TASKS)}")
    return TASKS[name]
