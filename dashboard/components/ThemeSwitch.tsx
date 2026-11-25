"use client";

import { useState } from "react";
import {
  applyTheme,
  readTheme,
  THEME_CHOICES,
  type ThemeChoice,
} from "../lib/theme";

const LABELS: Record<ThemeChoice, string> = {
  light: "Light",
  dark: "Dark",
  system: "System",
};

export function ThemeSwitch() {
  const [choice, setChoice] = useState<ThemeChoice>(() =>
    typeof window === "undefined" ? "system" : readTheme(),
  );

  return (
    <fieldset className="theme-switch">
      <legend>Theme</legend>
      {THEME_CHOICES.map((option) => (
        <label key={option}>
          <input
            type="radio"
            name="theme"
            value={option}
            checked={choice === option}
            onChange={() => {
              applyTheme(option);
              setChoice(option);
            }}
          />
          {LABELS[option]}
        </label>
      ))}
    </fieldset>
  );
}
