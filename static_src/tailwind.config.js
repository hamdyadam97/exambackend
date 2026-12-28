/** @type {import('tailwindcss').Config} */
module.exports = {
  darkMode: 'class',
  content: [
    '../templates/**/*.html',
    '../../apps/dashboard/**/*.py',
  ],
  theme: {
    extend: {
      colors: {
        brand: {
          50: '#eff5ff',
          100: '#dbe8fe',
          200: '#bfd5fe',
          300: '#93b8fd',
          400: '#5f92f9',
          500: '#3b72f3',
          600: '#1d63d8',
          700: '#1a4fb0',
          800: '#1b438f',
          900: '#1c3a73',
        },
      },
      fontFamily: {
        sans: ['Cairo', 'Inter', 'ui-sans-serif', 'system-ui', '-apple-system', 'BlinkMacSystemFont', 'sans-serif'],
      },
    },
  },
  plugins: [],
}
