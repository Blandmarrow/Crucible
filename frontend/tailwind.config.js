// Wraps a CSS custom-property colour so Tailwind v3 slash-opacity utilities
// (e.g. `bg-accent/10`, `bg-accent/30`) emit `color-mix()` instead of being
// silently dropped. Solid utilities (`bg-accent`, `text-fg`, …) keep bare
// `var(--...)`, keeping tokens single-sourced in `index.css` across dark mode,
// light mode, and `.on-media`.
function tokenColor(varName) {
  return ({ opacityVariable, opacityValue }) => {
    if (opacityValue === undefined || opacityVariable !== undefined) {
      return `var(${varName})`;
    }
    const raw = String(opacityValue).trim();
    if (raw.endsWith("%")) {
      return `color-mix(in srgb, var(${varName}) ${raw}, transparent)`;
    }
    const num = Number(raw);
    const pct =
      raw !== "" && Number.isFinite(num)
        ? `${Math.round(Math.min(1, Math.max(0, num)) * 10000) / 100}%`
        : `calc(${raw} * 100%)`;
    return `color-mix(in srgb, var(${varName}) ${pct}, transparent)`;
  };
}

/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{js,ts,jsx,tsx}"],
  theme: {
    extend: {
      fontFamily: {
        sans: ["Geist", "ui-sans-serif", "system-ui", "sans-serif"],
        mono: ["Geist Mono", "ui-monospace", "monospace"],
      },
      colors: {
        bg: tokenColor("--bg"),
        surface: {
          DEFAULT: tokenColor("--surface-1"),
          2: tokenColor("--surface-2"),
          3: tokenColor("--surface-3"),
          card: tokenColor("--surface-2"),
          hover: tokenColor("--surface-3"),
        },
        line: {
          DEFAULT: tokenColor("--line"),
          2: tokenColor("--line-2"),
        },
        fg: {
          DEFAULT: tokenColor("--fg"),
          mute: tokenColor("--fg-mute"),
          dim: tokenColor("--fg-dim"),
          soft: tokenColor("--fg-soft"),
          strong: tokenColor("--fg-strong"),
        },
        accent: {
          DEFAULT: tokenColor("--accent"),
          2: tokenColor("--accent-2"),
          deep: tokenColor("--accent-deep"),
          glow: tokenColor("--accent-glow"),
          hover: tokenColor("--accent-2"),
          // Green as text (`text-accent-text`): --accent is a fill colour and is
          // too light to read as text in light mode.
          text: tokenColor("--accent-text"),
        },
        "on-accent": tokenColor("--on-accent"),
        // Replaces Tailwind's own orange scale, which nothing uses: the UI takes
        // its orange from this token so it follows the theme.
        orange: tokenColor("--orange"),
        good: { DEFAULT: tokenColor("--good"), bg: tokenColor("--good-bg") },
        warn: { DEFAULT: tokenColor("--warn"), bg: tokenColor("--warn-bg") },
        bad: { DEFAULT: tokenColor("--bad"), bg: tokenColor("--bad-bg") },
        info: { DEFAULT: tokenColor("--info"), bg: tokenColor("--info-bg") },
      },
      borderRadius: {
        sm: "var(--r-sm)",
        DEFAULT: "var(--r)",
        lg: "var(--r-lg)",
        xl: "var(--r-xl)",
      },
      boxShadow: {
        sm: "var(--shadow-sm)",
        lg: "var(--shadow-lg)",
      },
    },
  },
  plugins: [],
};
