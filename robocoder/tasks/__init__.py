from robocoder.tasks.acrobot_swingup.task import TASK as ACROBOT_SWINGUP
from robocoder.tasks.arm_reach.task import TASK as ARM_REACH
from robocoder.tasks.biped_balance.task import TASK as BIPED_BALANCE
from robocoder.tasks.block_push.task import TASK as BLOCK_PUSH
from robocoder.tasks.block_push_wall.task import TASK as BLOCK_PUSH_WALL
from robocoder.tasks.cartpole_balance.task import TASK as CARTPOLE_BALANCE
from robocoder.tasks.cartpole_swingup.task import TASK as CARTPOLE_SWINGUP
from robocoder.tasks.pick_place.task import TASK as PICK_PLACE
from robocoder.tasks.so101_reach.task import TASK as SO101_REACH
from robocoder.tasks.so101_pick_place.task import TASK as SO101_PICK_PLACE
from robocoder.types import TaskSpec

TASKS: dict[str, TaskSpec] = {t.name: t for t in (CARTPOLE_BALANCE, ARM_REACH, BLOCK_PUSH, PICK_PLACE, BIPED_BALANCE, SO101_REACH, SO101_PICK_PLACE, CARTPOLE_SWINGUP, BLOCK_PUSH_WALL, ACROBOT_SWINGUP)}


def get_task(name: str) -> TaskSpec:
    if name not in TASKS:
        raise KeyError(f"unknown task {name!r}; available: {', '.join(TASKS)}")
    return TASKS[name]
