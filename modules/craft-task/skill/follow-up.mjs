function hasText(value) {
  return typeof value === "string" && value.trim().length > 0;
}

// The caller supplies observations for this assignment, never inferred receipts.
// A recommendation is not a delivery receipt or a change to the goal.
function blockedStep(original, manager, review) {
  const { step, reason, done, remaining, source, options, independentStep } = review;
  const open = { ...original, keepOpen: true, goalAction: "hold",
    independentStep: hasText(independentStep) ? independentStep : null };
  const missing = (limit) => ({ ...open, action: "independent-check",
    nextOwner: "manager-or-duty", limit });

  if (!hasText(manager) || manager.trim() !== manager || manager === original.owner)
    return missing("verify-direct-manager");
  if (![step, reason, done, remaining, source, options].every(hasText))
    return missing("incomplete-handoff");

  const notice = { step, reason, done, remaining, source, options };
  if (review.delivery === "unsent" && review.responsive === true)
    return { ...open, action: "escalate-in-line", nextOwner: original.owner,
      recipient: manager, notice };
  if (review.delivery !== "confirmed" || review.recipient !== manager ||
      !hasText(review.receipt))
    return missing("verify-delivery-without-resending");

  const waiting = { ...open, action: "review-obstacle", nextOwner: manager };
  if (original.goal === null) return { ...waiting, goalAction: "no-goal" };
  if (!hasText(original.goal)) return missing("verify-original-context");
  if (review.observedGoal !== original.goal || review.contextPreserved !== true)
    return missing("verify-original-context");
  if (review.release === "confirmed" && review.goalStatus === "blocked")
    return { ...waiting, goalAction: "verified-blocked" };
  if (review.release === "unavailable") return missing("record-unavailable");
  if (review.release !== "unattempted" || review.goalStatus !== "active" ||
      review.responsive !== true || review.canStopBlocked !== true)
    return missing("verify-release-without-retrying");

  return { ...waiting, nextOwner: original.owner, goalAction: "stop-blocked-and-verify" };
}

// Produce an instruction for the original assignment. No writes or dispatch.
export function followUp(assignment, review) {
  const { task, thread, owner, goal } = assignment;
  const original = { task, thread, owner, goal };
  if (![task, thread, owner].every(Boolean)) throw new Error("Missing assignment");

  if (review.blocked && !hasText(review.availableStep)) {
    return blockedStep(original, assignment.manager, review);
  }
  if (!review.partial && !review.blocked && review.accepted === true) {
    return { ...original, action: "check-closure-rules" };
  }

  const { reason, availableStep, criteria } = review;
  if (![reason, availableStep, criteria].every(hasText)) {
    throw new Error("Return requires reason, verifiable step and acceptance criteria");
  }
  let goalAction = "continue";
  if (review.goalClosed) {
    goalAction = goal && review.canResume === true
      ? "resume-same-and-verify" : "record-limit-and-continue";
  }
  return { ...original, action: "return", keepOpen: true, goalAction,
    reason, next: availableStep, criteria };
}
