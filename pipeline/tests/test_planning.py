from umgebung.common.config import load_defaults
from umgebung.fvdb_stage.planning import plan_training

CFG = load_defaults()["training"]


def test_small_dataset_keeps_fvdb_defaults():
    plan = plan_training(250, 3200, CFG)
    assert plan.max_epochs == 200 and not plan.budget_applied
    assert (plan.refine_start_epoch, plan.refine_stop_epoch, plan.refine_every_epoch) == (3, 100, 0.65)
    assert plan.image_downsample_factor == 2 and plan.train_long_side == 1600


def test_large_dataset_is_budgeted_and_schedule_scaled():
    plan = plan_training(1500, 1440, CFG)  # z. B. 360°-Video: 1440-px-Ansichten
    assert plan.budget_applied and plan.max_epochs == 40
    assert plan.total_steps == 60000
    assert plan.refine_stop_epoch == 20  # Hälfte des Trainings wie im Standard
    assert plan.image_downsample_factor == 1


def test_min_epochs_floor():
    plan = plan_training(10000, 1920, CFG)
    assert plan.max_epochs == CFG["min_epochs"]


def test_budget_disabled():
    plan = plan_training(1500, 1920, {**CFG, "step_budget": 0})
    assert plan.max_epochs == 200 and not plan.budget_applied
