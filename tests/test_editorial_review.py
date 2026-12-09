"""Counterexamples for the December review of the engineering policy."""
import pytest

from virt_report.processing import engineering, rank


@pytest.mark.parametrize("title", [
    "QEMU: fix stale reference in documentation",
    "virtio: add assertion to test fixture for packet loss",
    "vhost-net: rename stale test helper in unit tests",
    "KVM: fix memory leak in build script",
    "virtio-blk: refactor comments on flush ordering",
    "vfio: document migration rollback in README",
    "QEMU: fix a stale local variable name",
])
def test_maintenance_is_not_runtime_evidence(title):
    assert engineering.assess("[PATCH] " + title)["tier"] == 0


@pytest.mark.parametrize("title", ["[RFC] QEMU: add support", "virtio: fix stale reference",
                                   "KVM: discuss possible support for migration"])
def test_unsubstantiated_proposals_do_not_earn_an_engineering_slot(title):
    assert engineering.assess(title)["tier"] < 2


def message(n, body, author="reviewer"):
    return dict(subject="Re: extend state format", body_excerpt=body, author=author,
                url=f"https://example.org/{n}", created_at=f"2026-12-08T00:{n:02d}:00Z")


def test_middle_review_reveals_a_failure_hidden_by_a_final_ping():
    items = [message(1, "Add an optional field to the stream.", "author"),
             message(2, "Older guests cannot resume after migration; the destination rejects the new state."),
             message(3, "Thanks!")]
    assessment = rank.evaluate({"subject": "Extend state format"}, items)
    assert assessment["tier"] == 3 and "迁移" in assessment["operations"]


@pytest.mark.parametrize("body,expected", [
    ("Invalidate the x86 EPT mapping after changing permissions.", ["x86"]),
    ("The Arm GIC drops the pending interrupt on restore.", ["Arm"]),
    ("Flush the shared network queue.\n> on x86 VMX\n-- \nArm GIC team", []),
    ("We sell x86 and Arm servers.\nThe shared disk queue loses writes.", []),
])
def test_architecture_uses_authored_implementation_evidence(body, expected):
    assert rank.evaluate({"subject": "Update the state"}, [message(1, body)])["architectures"] == expected
