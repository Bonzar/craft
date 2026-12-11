"""Private typed, bounded terminal batch diagnostics; never a replay permit."""
from .model import ModelError

ADVISORY_REASONS=('does_not_cover','unsupported','citation_missing','unresolved','existing_covers')


class SemanticBatchRejection(ModelError):
    def __init__(self, reasons):
        self.reasons=tuple(reasons)
        if not 1<=len(self.reasons)<=2 or any(reason not in ADVISORY_REASONS for reason in self.reasons):
            raise ValueError('invalid safe batch verdict reason')
        super().__init__('independent checker rejected grounded batch proposal')


class BatchPublicationDrift(ModelError):
    def __init__(self, cause):
        if cause not in ('scope_or_material','snapshot_changed','lease_changed'):
            raise ValueError('invalid safe publication reason')
        self.cause=cause
        super().__init__('checked batch publication drift')


def note_transport_unknown(error):
    # Preserve original type/outcome used by the lower-level worker.
    error._base_batch_transport_unknown=True


def batch_failure_code(error):
    if getattr(error,'_base_batch_transport_unknown',False) is True:
        return 'provider_outcome_unknown'
    if isinstance(error,SemanticBatchRejection):
        return 'batch_semantic_no_'+ '_'.join(error.reasons)
    if isinstance(error,BatchPublicationDrift):
        return 'batch_publish_drift_'+error.cause
    return None
