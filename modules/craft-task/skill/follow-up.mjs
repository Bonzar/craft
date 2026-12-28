function hasText(value) {
  return typeof value === "string" && value.trim().length > 0;
}

// Produce an instruction for the original assignment. No writes or dispatch.
export function followUp(assignment, review) {
  const { task, thread, owner, goal } = assignment;
  const original = { task, thread, owner, goal };
  if (![task, thread, owner].every(Boolean)) throw new Error("Missing assignment");

  if (review.blocked && !hasText(review.availableStep)) {
    return { ...original, action: "escalate-in-line", keepOpen: true };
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
