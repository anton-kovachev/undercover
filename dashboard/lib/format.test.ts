import { expect, it } from "vitest";
import {
  decisionLabel,
  formatClaimType,
  formatMoney,
  policyWordingCategory,
  statusLabel,
} from "./format";

it("formats money as US dollars", () => {
  expect(formatMoney(1250)).toBe("$1,250.00");
  expect(formatMoney(0)).toBe("$0.00");
});

it("uses plain labels", () => {
  expect(statusLabel("waiting_for_sign_off")).toBe("Waiting for sign-off");
  expect(decisionLabel("refer")).toBe("Referred");
  expect(formatClaimType("trip_delay")).toBe("Trip delay");
});

it("maps claim types to policy wording categories", () => {
  expect(policyWordingCategory("trip_cancellation")).toBe(
    "Cancellation and Interruption",
  );
  expect(policyWordingCategory("trip_interruption")).toBe(
    "Cancellation and Interruption",
  );
  expect(policyWordingCategory("emergency_medical")).toBe("Emergency Medical");
});
