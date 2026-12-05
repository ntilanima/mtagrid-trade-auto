/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{js,jsx}'],
  theme: {
    extend: {
      colors: {
        ink: '#090A0F',
        panel: '#11131A',
        line: '#1E2230',
        //: Secondary text. zinc-500 (#71717A) measured 3.8–4.1:1 against the
        //: console's near-black surfaces, below the 4.5:1 WCAG AA floor for normal
        //: text — and it carries real content (empty-state guidance, "adapter not
        //: connected", per-cell reasons), not decoration. This is the lightest
        //: step that still reads as secondary against zinc-400 body text and
        //: clears AA at 10–12 px (~5.8:1 on the panel colour).
        muted: '#8F8F9B',
      },
      fontFamily: {
        mono: ['ui-monospace', 'SFMono-Regular', 'Menlo', 'monospace'],
      },
    },
  },
  plugins: [],
};
