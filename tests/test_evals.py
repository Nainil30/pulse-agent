from evals.run_evals import main


def test_trajectory_evals_pass_with_demo_model():
    assert main("demo") == 0
