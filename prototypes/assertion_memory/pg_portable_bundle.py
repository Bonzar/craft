"""Protected Base PostgreSQL composition and fail-closed portable readiness."""
from contextlib import asynccontextmanager
from dataclasses import dataclass
from enum import StrEnum


class UnqualifiedFamily(StrEnum):
    MACHINE_PRODUCER_GENERATION = 'machine_producer_registration_report_and_rearm'
    MACHINE_CAPTURE_COMPATIBILITY = 'machine_single_capture_process_and_artifact_storage'
    PRIVATE_RAW_SOURCE_EXPORT = 'private_machine_source_session_export_and_pinned_pagination'
    PRIVATE_GRAPH_AND_TRACE_READS = 'private_machine_search_history_provenance_artifacts_status_and_execution'
    PRIVATE_GENERAL_QUERY = 'portable_general_query_bounds_and_temporal_controls'
    PRIVATE_GENERAL_LINKS = 'portable_general_answer_update_and_followup'
    OWNER_DEVICE_CLEAR = 'portable_confirmed_clear_and_producer_lifecycle'
    CANONICAL_PROFILE = 'portable_single_generation_composition'
    HOSTED_CONFIG = 'configured_existing_hosted_profile_unchanged_availability'
    EXACT_CAPACITY = 'portable_native_50_50_50'
    RELEASE_ACCEPTANCE = 'exact_stage_live_model_release_acceptance'


@dataclass(frozen=True)
class PortablePGReadiness:
    """Non-secret qualification metadata. Never a runtime admission receipt."""
    components_locally_qualified: tuple[str,...]
    unqualified: tuple[UnqualifiedFamily,...]
    release_gaps: tuple[str,...]

    @classmethod
    def assess(cls, blueprint, database_receipt, *, hosted_enabled):
        pin=blueprint.postgres.migration_version
        coherent=(database_receipt.get('stage'),database_receipt.get('migration_version'),
                  database_receipt.get('generation'),database_receipt.get('candidate_ready'))==(
                      blueprint.stage,pin,'initial',True)
        components=()
        if coherent and pin in (45,46,47,49):
            components=('bounded_machine_capture_and_query','same_stage_shared_native_workers',
                        'protected_owner_graph_queue_and_existing_metadata')
            if pin>=46:
                components+=('native_50_50_50',)
        gaps=tuple(family for family in UnqualifiedFamily
                   if (hosted_enabled or family is not UnqualifiedFamily.HOSTED_CONFIG)
                   and ('native_50_50_50' not in components or family is not UnqualifiedFamily.EXACT_CAPACITY))
        return cls(components,gaps,tuple(database_receipt.get('missing_product_routes',())))

    def public_receipt(self, database_receipt):
        return dict(database_receipt,portable_runtime_ready=False,
                    locally_qualified_components=self.components_locally_qualified,
                    unqualified_operation_families=tuple(family.value for family in self.unqualified))

    def refuse_normal_start(self, blueprint):
        # The current bundle cannot represent a full qualified operating
        # profile. Do not treat absent/empty metadata as release admission.
        reasons=dict.fromkeys((*self.release_gaps,*(x.value for x in self.unqualified),
                               *blueprint.plan()['missing']))
        raise ValueError('PostgreSQL is not supported by the portable Base runtime yet: '+', '.join(reasons))


@asynccontextmanager
async def protected_pg_review_lifespan(machine, *, maintenance, pairs, on_worker_error,
                                      owner_role, visual_role, origin, owner_state, owner_password,
                                      session, scope, private_port, browser_port, release_identity,
                                      on_browser_failure=None, interval=.5, devices=None):
    """Compose the bounded already-qualified internal lifespans, no API listener."""
    from .pg_owner_visual_binding import protected_pg_owner_visual
    from .pg_worker_binding import protected_pg_workers

    if private_port==browser_port:
        raise ValueError('protected Base and owner listeners must be distinct')
    async with protected_pg_workers(machine,maintenance=maintenance,pairs=pairs,
                                    on_error=on_worker_error,interval=interval):
        async with protected_pg_owner_visual(machine,owner_role=owner_role,visual_role=visual_role,
                origin=origin,state=owner_state,owner_password=owner_password,session=session,scope=scope,
                port=browser_port,release_identity=release_identity,on_failure=on_browser_failure,devices=devices):
            yield
