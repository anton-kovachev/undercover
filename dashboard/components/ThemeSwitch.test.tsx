import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it } from "vitest";
import { THEME_STORAGE_KEY } from "../lib/theme";
import { ThemeSwitch } from "./ThemeSwitch";

beforeEach(() => {
  window.localStorage.clear();
  document.documentElement.removeAttribute("data-theme");
});

afterEach(cleanup);

it("defaults to the system theme with no attribute", () => {
  render(<ThemeSwitch />);
  const system: HTMLInputElement = screen.getByLabelText("System");
  expect(system.checked).toBe(true);
  expect(document.documentElement.hasAttribute("data-theme")).toBe(false);
});

it("stores a dark choice and sets data-theme", () => {
  render(<ThemeSwitch />);
  fireEvent.click(screen.getByLabelText("Dark"));
  expect(document.documentElement.getAttribute("data-theme")).toBe("dark");
  expect(window.localStorage.getItem(THEME_STORAGE_KEY)).toBe("dark");
});

it("goes back to system by clearing the attribute and the stored choice", () => {
  render(<ThemeSwitch />);
  fireEvent.click(screen.getByLabelText("Light"));
  expect(document.documentElement.getAttribute("data-theme")).toBe("light");
  fireEvent.click(screen.getByLabelText("System"));
  expect(document.documentElement.hasAttribute("data-theme")).toBe(false);
  expect(window.localStorage.getItem(THEME_STORAGE_KEY)).toBeNull();
});

it("starts from the stored choice and ignores unknown values", () => {
  window.localStorage.setItem(THEME_STORAGE_KEY, "dark");
  const { unmount } = render(<ThemeSwitch />);
  const dark: HTMLInputElement = screen.getByLabelText("Dark");
  expect(dark.checked).toBe(true);
  unmount();
  window.localStorage.setItem(THEME_STORAGE_KEY, "purple");
  render(<ThemeSwitch />);
  const system: HTMLInputElement = screen.getByLabelText("System");
  expect(system.checked).toBe(true);
});
