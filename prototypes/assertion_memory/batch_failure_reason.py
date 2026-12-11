"""Private typed, bounded terminal batch diagnostics; never a replay permit."""
from .model import ModelError

ADVISORY_REASONS=('does_not_cover','unsupported','citation_missing','unresolved','existing_covers')


class SemanticBatchRejection(ModelError):
    def __init__(self, reasons):
        self.reasons=tuple(reasons)
        if not 1<=len(self.reasons)<=2 or any(reason not in ADVISORY_REASONS for reason in self.reasons):
            raise ValueError('invalid safe batch verdict reason')
        super().__init__('independent checker rejected grounded batch proposal')


_PUBLICATION_CAUSES=('scope_or_material','snapshot_changed','lease_changed')


def tag_publication_drift(error, cause):
    if cause not in _PUBLICATION_CAUSES:
        raise ValueError('invalid safe publication reason')
    error._base_batch_publication_drift=cause
    return error


def publication_drift(error):
    cause=getattr(error,'_base_batch_publication_drift',None)
    return cause if type(cause) is str and cause in _PUBLICATION_CAUSES else None


def note_transport_unknown(error):
    # Preserve original type/outcome used by the lower-level worker.
    error._base_batch_transport_unknown=True


def batch_failure_code(error):
    if getattr(error,'_base_batch_transport_unknown',False) is True:
        return 'provider_outcome_unknown'
    if isinstance(error,SemanticBatchRejection):
        return 'batch_semantic_no_'+ '_'.join(error.reasons)
    cause=publication_drift(error)
    if cause is not None:
        return 'batch_publish_drift_'+cause
    return None
