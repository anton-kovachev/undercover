import { expect, it } from "vitest";
import { handlers } from "../test-data/fixtures";
import { describeAccess } from "./handlerAccess";

it("allows everything when sign-in is not configured", () => {
  const access = describeAccess(false, null, handlers);
  expect(access.canApprove).toBe(true);
  expect(access.handler).toBeNull();
  expect(access.reason).toBeNull();
});

it("finds the signed-in handler by email ignoring case", () => {
  const access = describeAccess(
    true,
    "DANA.Whitfield@undercover.example",
    handlers,
  );
  expect(access.handler?.name).toBe("Dana Whitfield");
  expect(access.canApprove).toBe(true);
});

it("explains why a handler under the limit cannot approve", () => {
  const access = describeAccess(true, "sam.reed@undercover.example", handlers);
  expect(access.canApprove).toBe(false);
  expect(access.reason).toBe(
    "Sam Reed cannot sign off payouts over the approval limit.",
  );
});

it("refuses an account that is not a handler", () => {
  const access = describeAccess(true, "x@y.z", handlers);
  expect(access.canApprove).toBe(false);
  expect(access.reason).toBe("Your account is not on the handler list.");
  expect(describeAccess(true, null, handlers).canApprove).toBe(false);
});
