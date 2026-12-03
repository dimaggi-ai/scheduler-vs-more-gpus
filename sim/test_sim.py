"""Simulator invariant tests. Run: python3 test_sim.py (takes a few seconds)."""

import math

from simulator import (
    Config,
    Job,
    Simulation,
    expected_gpu_hours_per_job,
    SIZE_PROBS,
    MEAN_DURATION_H,
    capped_lognormal_mean, DURATION_LOG_SIGMA, MAX_DURATION_H,
)


def test_rigid_current_fit_skips_blocked_head_and_recovers_with_capacity():
    """A fitting later job starts without reserving capacity for the head."""
    sim = Simulation(Config(horizon_days=1, seed=7), "rigid-fifo")
    sim.inf_alloc = 0.0
    head = Job(jid=1, size=8, work=80.0, submit_step=0,
               tier="batch", elastic=False, min_size=8)
    later = Job(jid=2, size=2, work=20.0, submit_step=0,
                tier="batch", elastic=False, min_size=2)
    sim.queue = [head, later]
    sim._admit(cap=2, t=1)
    assert sim.queue == [head]
    assert sim.running == [later]
    assert head.status == "QUEUED" and head.first_start_step is None
    assert later.status == "RUNNING" and later.alloc == 2
    assert sim.train_alloc() == 2

    # Repeating the same capacity does not invent space or start the head.
    sim._admit(cap=2, t=2)
    assert sim.queue == [head] and sim.running == [later]
    # Restored capacity admits the waiting head while preserving the later job.
    sim._admit(cap=10, t=3)
    assert sim.queue == [] and sim.running == [later, head]
    assert head.status == "RUNNING" and head.alloc == 8
    assert head.first_start_step == 3 and later.first_start_step == 1
    assert sim.train_alloc() == 10


def test_rigid_admission_spends_budget_once_and_recovers_with_capacity():
    """A second fitting request cannot reuse GPUs spent in the same scan."""
    sim = Simulation(Config(horizon_days=1, seed=7), "rigid-fifo")
    sim.inf_alloc = 0.0
    first = Job(jid=1, size=2, work=20.0, submit_step=0,
                tier="batch", elastic=False, min_size=2)
    second = Job(jid=2, size=2, work=20.0, submit_step=0,
                 tier="batch", elastic=False, min_size=2)
    sim.queue = [first, second]
    sim._admit(cap=2, t=1)
    assert sim.train_alloc() == 2
    assert sim.running == [first] and sim.queue == [second]
    assert second.status == "QUEUED" and second.first_start_step is None

    sim._admit(cap=2, t=2)
    assert sim.running == [first] and sim.queue == [second]
    sim._admit(cap=4, t=3)
    assert sim.train_alloc() == 4
    assert sim.running == [first, second] and sim.queue == []
    assert first.alloc == second.alloc == 2
    assert first.first_start_step == 1 and second.first_start_step == 3


def test_elastic_admission_uses_remaining_budget_then_restores_full_size():
    """Minimum size gates admission; it is not the shrunk allocation target."""
    sim = Simulation(Config(horizon_days=1, seed=7), "intent-closed-loop")
    sim.inf_alloc = 1.0
    running = Job(jid=1, size=2, work=20.0, submit_step=0,
                  tier="batch", elastic=False, min_size=2)
    elastic = Job(jid=2, size=8, work=80.0, submit_step=0,
                  tier="batch", elastic=True, min_size=2)
    sim._start(running, 2, t=0)
    sim.queue = [elastic]
    # Only one GPU remains after inference and the running job: below minimum.
    sim._admit(cap=4, t=1)
    assert sim.queue == [elastic] and sim.running == [running]
    assert elastic.status == "QUEUED" and elastic.first_start_step is None
    # Four GPUs remain, strictly between minimum 2 and requested size 8.
    sim._admit(cap=7, t=2)
    assert sim.queue == [] and sim.running == [running, elastic]
    assert elastic.alloc == 4 and elastic.first_start_step == 2
    assert sim.train_alloc() + int(sim.inf_alloc) == 7
    sim._intent_restore(cap=7, t=100)
    assert elastic.alloc == 4
    sim._intent_restore(cap=11, t=101)
    assert elastic.alloc == 8 and running.alloc == 2
    assert sim.train_alloc() + int(sim.inf_alloc) == 11
    assert elastic.first_start_step == 2


def test_size_distribution_meta_shaped():
    """Job mix must reproduce Meta's shape: most jobs small, most GPU-time large."""
    assert math.isclose(sum(p for _, p in SIZE_PROBS), 1.0, abs_tol=1e-9)
    total = expected_gpu_hours_per_job()
    small_time = sum(p * s * capped_lognormal_mean(MEAN_DURATION_H[s], DURATION_LOG_SIGMA, MAX_DURATION_H) for s, p in SIZE_PROBS if s < 8)
    big_time = sum(p * s * capped_lognormal_mean(MEAN_DURATION_H[s], DURATION_LOG_SIGMA, MAX_DURATION_H) for s, p in SIZE_PROBS if s >= 256)
    small_jobs = sum(p for s, p in SIZE_PROBS if s < 8)
    assert small_jobs > 0.6            # most jobs are tiny...
    assert small_time / total < 0.10   # ...but under 10% of GPU-time (arXiv:2410.21680)
    assert big_time / total > 0.50     # 256+ jobs dominate GPU-time (arXiv:2410.21680)


def test_offered_load_expectation():
    import numpy as np
    assert capped_lognormal_mean(2, 0, 168) == 2
    assert capped_lognormal_mean(200, 0, 168) == 168
    assert math.isclose(expected_gpu_hours_per_job(), 268.31712871483074, rel_tol=1e-12)
    rng = np.random.default_rng(20260910)
    for median in (2, 6, 16, 36):
        measured = np.minimum(rng.lognormal(math.log(median), .8, 500000), 168).mean()
        assert math.isclose(measured, capped_lognormal_mean(median, .8, 168), rel_tol=.006)
    cfg = Config()
    target = cfg.offered_load * (cfg.gpus - cfg.inf_base - cfg.inf_diurnal_amp)
    arrivals_per_hour = target / expected_gpu_hours_per_job()
    assert math.isclose(arrivals_per_hour * expected_gpu_hours_per_job(), target)


def test_determinism():
    a = Simulation(Config(horizon_days=3, seed=7), "intent-closed-loop").run()
    b = Simulation(Config(horizon_days=3, seed=7), "intent-closed-loop").run()
    assert a == b


def test_factorial_controls_preserve_work_and_disable_resize():
    cfg=Config(horizon_days=4,seed=5,power_envelope=True)
    a=Simulation(cfg,'intent-closed-loop')
    b=Simulation(cfg,'intent-closed-loop',track_demand=False,elasticity=False)
    assert [(j.work,j.size,j.submit_step) for j in a.jobs] == [(j.work,j.size,j.submit_step) for j in b.jobs]
    b._intent_controller(cfg.gpus,0,0)
    assert b.inf_alloc == b.inf_reservation
    assert b.run()['resizes'] == 0


def test_seed_changes_results():
    a = Simulation(Config(horizon_days=3, seed=7), "rigid-fifo").run()
    b = Simulation(Config(horizon_days=3, seed=8), "rigid-fifo").run()
    assert a != b


def test_accounting_conservation():
    """envelope = productive + all stranded components, per policy/scenario."""
    for policy in ("rigid-fifo", "tiered-preemption", "intent-closed-loop"):
        for kw in ({}, {"power_envelope": True, "failures": True, "inf_surges": True}):
            r = Simulation(Config(horizon_days=4, seed=11, **kw), policy).run()
            total = (
                r["productive_gpu_h"]
                + r["stranded_idle_gpu_h"]
                + r["stranded_reservation_gpu_h"]
                + r["stranded_train_overhead_gpu_h"]
            )
            # identity is exact pre-rounding; reported values are rounded to
            # 0.1 GPU-h, so allow the worst-case sum of rounding errors
            assert math.isclose(total, r["envelope_gpu_h"], abs_tol=0.5), (policy, kw)
            assert r["envelope_gpu_h"] <= r["nominal_gpu_h"] + 1e-6
            assert 0.0 <= r["slo_attainment"] <= 1.0
            assert 0.0 <= r["train_ettr"] <= 1.0


def test_rigid_policy_never_preempts_gracefully():
    r = Simulation(
        Config(horizon_days=4, seed=5, power_envelope=True), "rigid-fifo"
    ).run()
    assert r["preemptions"] == 0
    assert r["resizes"] == 0
    assert r["emergency_kills"] > 0        # power shed must kill something
    assert r["work_lost_gpu_h"] > 0


def test_tiered_policy_prefers_graceful():
    r = Simulation(
        Config(horizon_days=4, seed=5, power_envelope=True), "tiered-preemption"
    ).run()
    assert r["preemptions"] > 0
    assert r["emergency_kills"] == 0       # no failures configured -> none


def test_intent_only_policy_resizes():
    for policy, expect in (
        ("rigid-fifo", 0),
        ("tiered-preemption", 0),
    ):
        r = Simulation(Config(horizon_days=4, seed=5, power_envelope=True), policy).run()
        assert r["resizes"] == expect, policy
    r = Simulation(
        Config(horizon_days=4, seed=5, power_envelope=True), "intent-closed-loop"
    ).run()
    assert r["resizes"] > 0


def test_failures_cause_lost_work_everywhere():
    for policy in ("rigid-fifo", "tiered-preemption", "intent-closed-loop"):
        r = Simulation(Config(horizon_days=6, seed=3, failures=True), policy).run()
        assert r["emergency_kills"] > 0, policy
        assert r["work_lost_gpu_h"] > 0, policy


def test_intent_recovers_reservation_waste():
    """Demand-tracking must waste far less reservation than peak-provisioning."""
    base = dict(horizon_days=6, seed=13)
    rigid = Simulation(Config(**base), "rigid-fifo").run()
    intent = Simulation(Config(**base), "intent-closed-loop").run()
    assert intent["stranded_reservation_gpu_h"] < 0.5 * rigid["stranded_reservation_gpu_h"]


def test_all_policies_same_offered_workload():
    base = dict(horizon_days=3, seed=21)
    subs = {
        p: Simulation(Config(**base), p).run()["jobs_submitted"]
        for p in ("rigid-fifo", "tiered-preemption", "intent-closed-loop")
    }
    assert len(set(subs.values())) == 1, subs


def test_identical_event_timeline_across_policies():
    """Failure/surge timing must be policy-independent by construction:
    the envelope (cap after failures and power) must match exactly."""
    base = dict(horizon_days=6, seed=17, failures=True, power_envelope=True, inf_surges=True)
    envs = {
        p: Simulation(Config(**base), p).run()["envelope_gpu_h"]
        for p in ("rigid-fifo", "tiered-preemption", "intent-closed-loop")
    }
    assert len(set(envs.values())) == 1, envs


if __name__ == "__main__":
    for fn in sorted(k for k in dir() if k.startswith("test_")):
        globals()[fn]()
        print(f"ok {fn}")
    print("all simulator tests passed")
