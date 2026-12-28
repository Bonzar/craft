function hasText(value) {
  return typeof value === "string" && value.trim().length > 0;
}

// Distinct observations: a manual result can never serve as a recovery check.
function technicalReview(t) {
  const manual = t.manual;
  const fallbackAllowed = t.primary === "exhausted" && t.alternatives === "exhausted" &&
    manual?.authorized === true && manual.viaEntryPoint === true;
  const userProof = fallbackAllowed && manual.status === "success" && hasText(manual.source)
    ? manual.source : t.userSource;
  const recovery = t.recovery;
  const mechanismProof = recovery?.route === "normal" && recovery.status === "success" &&
    hasText(recovery.source) && recovery.source !== userProof &&
    recovery.source !== manual?.source ? recovery.source : null;
  let next = "verify-existing-attempt";
  if (t.primary === "untried") next = "normal-route";
  else if (t.alternatives === "available") next = "normal-alternatives";
  else if (hasText(userProof)) next = "retain-user-result";
  else if (fallbackAllowed && manual.status === "untried" && !manual.source)
    next = "one-manual-end-to-end-check";
  return { next, userProof: hasText(userProof) ? userProof : null,
    mechanismProof, repairWithOwner: !mechanismProof };
}

// The caller supplies observations for this assignment, never inferred receipts.
// A recommendation is not a delivery receipt or a change to the goal.
function blockedStep(original, assignment, review, impossible, availableWork) {
  const { manager, topManager, externalEntry } = assignment;
  const { step, reason, done, remaining, source, options, independentStep } = review;
  const open = { ...original, keepOpen: true, goalAction: impossible ? "hold" : "continue",
    independentStep: hasText(independentStep) ? independentStep : null };
  const missing = (limit) => ({ ...open, action: "independent-check",
    nextOwner: "manager-or-duty", limit });

  if (!hasText(manager) || manager.trim() !== manager || manager === original.owner)
    return missing("verify-direct-manager");
  if (![topManager, externalEntry].every(id => hasText(id) && id === id.trim()) ||
      topManager === externalEntry || original.owner === externalEntry ||
      (manager === externalEntry) !== (original.owner === topManager))
    return missing("verify-escalation-line");
  if (![step, reason, done, remaining, source, options].every(hasText))
    return missing("incomplete-handoff");

  const notice = { step, reason, done, remaining, source, options, availableWork };
  if (review.delivery === "unsent" && review.responsive === true)
    return { ...open, action: "escalate-in-line", nextOwner: original.owner,
      recipient: manager, notice };
  if (review.delivery !== "confirmed" || review.recipient !== manager ||
      !hasText(review.receipt))
    return missing("verify-delivery-without-resending");

  const waiting = { ...open, action: "review-obstacle", nextOwner: manager };
  if (!impossible) return waiting;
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

function returnGoalAction(goal, review) {
  if (!review.goalClosed || ["active", "paused", "cancelled", "canceled"].includes(review.goalStatus)) return "continue";
  const sameGoal = hasText(goal) &&
    (review.observedGoal === undefined || review.observedGoal === goal);
  return sameGoal && review.canResume === true
    ? "resume-same-and-verify" : "record-limit-and-continue";
}

// Produce an instruction for the original assignment. No writes or dispatch.
export function followUp(assignment, review) {
  const { task, thread, owner, goal } = assignment;
  const original = { task, thread, owner, goal };
  if (![task, thread, owner].every(Boolean)) throw new Error("Missing assignment");

  const technical = review.technical && technicalReview(review.technical);
  const stop = review.sessionStop;
  // No timeout, failed operation or missing observation is a session-level finding.
  const routeAvailable = technical && ["normal-route", "normal-alternatives",
    "one-manual-end-to-end-check"].includes(technical.next);
  const availableWork = [...new Set([review.availableStep, review.independentStep,
    routeAvailable ? technical.next : null].filter(hasText))];
  const impossible = availableWork.length === 0 && stop?.scope === "session" && stop.thread === thread &&
    stop.source !== review.receipt &&
    stop.continuation === "impossible" && hasText(stop.source);
  const unresolved = review.unverifiedCriterion || review.waiting ||
    review.negativeResult || review.operationFailed || review.timerUnobserved ||
    review.missedSignals > 0;
  if (impossible || unresolved || (technical && (!technical.userProof ||
      !technical.mechanismProof)) || (review.blocked && !hasText(review.availableStep))) {
    const plan = blockedStep(original, assignment, review, impossible, availableWork);
    // A delivery receipt establishes neither a first response nor a repair.
    const goalAction = review.partial && availableWork.length > 0
      ? returnGoalAction(goal, review) : plan.goalAction;
    return { ...plan, goalAction, responseDue: assignment.responseDue ?? null,
      resolutionDue: assignment.resolutionDue ?? null,
      technical, facts: review.facts, unknown: review.unknown,
      criterion: review.unverifiedCriterion || review.criteria || review.remaining,
      criterionOwner: owner, nextStep: availableWork[0],
      managerActions: ["return-available-steps", "refer-to-specialist"] };
  }
  if (!review.partial && !review.blocked && review.accepted === true) {
    return { ...original, action: "check-closure-rules", ...(technical && { technical }) };
  }

  const { reason, availableStep, criteria } = review;
  if (![reason, availableStep, criteria].every(hasText)) {
    throw new Error("Return requires reason, verifiable step and acceptance criteria");
  }
  const goalAction = returnGoalAction(goal, review);
  return { ...original, action: "return", keepOpen: true, goalAction,
    ...(technical && { technical }),
    reason, next: availableStep, criteria };
}
