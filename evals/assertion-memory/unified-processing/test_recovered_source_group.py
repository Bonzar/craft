"""Focused stock-worker eval for recovered source groups with scripted native wire."""

from prototypes.assertion_memory import native_checked_main_wire_test


def load_tests(loader, _discovered, _pattern):
    cases = (
        'test_independent_facts_found_during_revision_reach_fresh_native_check',
        'test_recovered_group_rejects_duplicate_paraphrase_before_native_choices',
        'test_recovered_child_no_returns_entire_group_to_main_and_rechecks_both',
        'test_recovered_child_repair_cannot_reoffer_unchanged_rejected_claim',
        'test_recovered_child_repair_cannot_drop_a_slot',
        'test_recovered_child_repair_cannot_omit_durable_meaning',
        'test_recovered_group_keeps_no_partial_writes_on_independent_native_no',
        'test_recovered_group_rolls_back_first_write_if_second_publish_fails',
    )
    return loader.loadTestsFromNames(
        [f'DraftRevisionStockWire.{case}' for case in cases],
        module=native_checked_main_wire_test,
    )
