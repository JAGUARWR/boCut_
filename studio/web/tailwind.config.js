export default {
  content: ["./index.html", "./src/**/*.{js,ts,jsx,tsx}"],
  theme: {
    extend: {
      colors: {
        studio: {
          bg: "#09090B",
          panel: "#111113",
          card: "#18181B",
          raised: "#222226",
          border: "rgba(255, 255, 255, 0.07)",
          accent: "#FAFAFA",
          accentHover: "#E4E4E7",
          green: "#6EE7B7",
          red: "#E57373",
        },
      },
    },
  },
  plugins: [],
};
