# Improvement recipe

1. Read the results. If the current version has not yet been measured in this
   round, run its baseline first: one evaluation-set evaluation and two
   held-out evaluations, each on the whole set, then read the results again.
2. Find where the agent goes wrong: the wrong decisions, and the right ones
   with the weakest explanations. Work from the counts by kind of mistake;
   never name a claim and never use a claim's content as an example.
3. Propose one focused change to the instructions, the model or the reasoning
   effort that addresses the evidence. Only models in the allowed list can be
   proposed. A handler will approve or reject it; if it is rejected, read the
   reason and propose something different.
4. After approval, run the same three evaluations on the new version.
5. Conclude the round: the system keeps the version only when it meets every
   objective, nothing got worse beyond its tolerance and at least one measure
   is clearly better. Otherwise it rolls back.
6. Propose an improved version of this recipe, and stop.
