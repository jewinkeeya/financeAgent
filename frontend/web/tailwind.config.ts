import type { Config } from "tailwindcss";

const config: Config = {
  content: [
    "./src/**/*.{ts,tsx}",
    "../ui/src/**/*.{ts,tsx}",
    "../contracts/src/**/*.{ts,tsx}",
  ],
  theme: {
    extend: {
      // Semantic colors shared by all web surfaces. Components should prefer
      // these names instead of ad hoc hex values in page files.
      colors: {
        page: "var(--page)",
        panel: "var(--panel)",
        surface: "var(--surface)",
        ink: "var(--ink)",
        muted: "var(--muted)",
        line: "var(--line)",
        accent: "var(--accent)",
        "brand-start": "var(--brand-start)",
        "brand-end": "var(--brand-end)",
        success: {
          DEFAULT: "var(--success)",
          foreground: "var(--success-foreground)",
          soft: "var(--success-soft)",
        },
        warning: {
          DEFAULT: "var(--warning)",
          foreground: "var(--warning-foreground)",
          soft: "var(--warning-soft)",
        },
        danger: {
          DEFAULT: "var(--danger)",
          foreground: "var(--danger-foreground)",
          soft: "var(--danger-soft)",
        },
      },
      // Shared font stacks are provided by global CSS variables in the SPA shell.
      fontFamily: {
        display: ["var(--font-display)"],
        mono: ["var(--font-mono)"],
        sans: ["var(--font-sans)"],
      },
      // Named radii keep controls, cards, and panels visually consistent.
      borderRadius: {
        card: "var(--radius-card)",
        control: "var(--radius-control)",
        panel: "var(--radius-panel)",
        pill: "var(--radius-pill)",
      },
      // Shadows are limited to a short ladder so elevation stays intentional.
      boxShadow: {
        brand: "var(--shadow-brand)",
        card: "var(--shadow-card)",
        focus: "var(--shadow-focus)",
        floating: "var(--shadow-floating)",
        soft: "var(--shadow-soft)",
      },
      // Named widths make layout decisions reusable across pages.
      maxWidth: {
        content: "72rem",
        reading: "48rem",
        workspace: "80rem",
      },
    },
  },
  plugins: [],
};

export default config;
