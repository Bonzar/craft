// Inputs are normalized by the caller. Never infer the observed thread from
// the request or fill a missing result from the list of saved environments.
function validId(value) {
  return typeof value === "string" && value.trim() === value &&
    value.length > 0 && !/^(default|unknown)$/i.test(value);
}

export function admission({ selection, threadId, observation } = {}) {
  if (selection?.kind !== "saved" || selection.explicit !== true ||
      !validId(selection.id)) return "stop-before-launch";

  if (!validId(threadId) || observation?.threadId !== threadId ||
      observation.origin !== "target-session" || observation.fresh !== true ||
      observation.kind !== "saved" || observation.error ||
      observation.status?.source_config_id !== selection.id) {
    return "deny";
  }
  return "eligible";
}
