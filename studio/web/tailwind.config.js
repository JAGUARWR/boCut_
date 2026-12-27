/** @type {import('tailwindcss').Config} */
const withVar = (name) => `rgb(var(--${name}-rgb) / <alpha-value>)`;

export default {
  content: ["./index.html", "./src/**/*.{js,ts,jsx,tsx}"],
  theme: {
    extend: {
      fontFamily: {
        sans: ['Inter', 'Segoe UI', 'system-ui', '-apple-system', 'sans-serif'],
        mono: ['ui-monospace', 'SFMono-Regular', 'Cascadia Mono', 'Segoe UI Mono', 'monospace'],
      },
      colors: {
        bg0: withVar("bg-0"),
        bg1: withVar("bg-1"),
        card: withVar("surface-1"),
        raised: withVar("surface-2"),
        "surface-3": withVar("surface-3"),
        line: "rgba(255, 255, 255, 0.08)",
        "line-strong": "rgba(255, 255, 255, 0.14)",
        text: withVar("text"),
        text2: withVar("text-2"),
        text3: withVar("text-3"),
        accent: withVar("accent"),
        "accent-strong": withVar("accent-strong"),
        cta: withVar("cta"),
        "cta-hover": withVar("cta-hover"),
        "cta-ink": withVar("cta-ink"),
        success: withVar("success"),
        warning: withVar("warning"),
        danger: withVar("danger"),
        studio: {
          bg: "rgb(var(--bg-0-rgb) / <alpha-value>)",
          panel: "rgb(var(--bg-1-rgb) / <alpha-value>)",
          card: "rgb(var(--surface-1-rgb) / <alpha-value>)",
          raised: "rgb(var(--surface-2-rgb) / <alpha-value>)",
          border: "rgba(255, 255, 255, 0.08)",
          accent: "rgb(var(--accent-rgb) / <alpha-value>)",
          accentHover: "rgb(var(--accent-strong-rgb) / <alpha-value>)",
          green: "rgb(var(--success-rgb) / <alpha-value>)",
          red: "rgb(var(--danger-rgb) / <alpha-value>)",
        },
      },
      borderRadius: {
        "3xl": "20px",
      },
      transitionTimingFunction: {
        studio: "cubic-bezier(0.22, 1, 0.36, 1)",
      },
    },
  },
  plugins: [],
};
