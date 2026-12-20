/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  corePlugins: { preflight: false }, // AntD owns the base styles
  theme: { extend: {} },
  plugins: [],
};
