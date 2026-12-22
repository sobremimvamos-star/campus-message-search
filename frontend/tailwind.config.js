/**
 * Tailwind 配置 —— 设计令牌来自 DESIGN.md 9.3（与 prototypes/prototype.html 一致）。
 *
 * ⚠️ 颜色值不写死在这里，而是引用 style.css 里的 CSS 变量。
 *    这样「深浅主题」只需要换一套变量，不需要 dark: 前缀写两遍，
 *    也保证了原型、设计文档、正式实现三者的色值永远一致。
 *
 * ⚠️ 分类色放在 cat.* 命名空间下（bg-cat-blue 而不是 bg-blue），
 *    刻意避开 Tailwind 自带的 blue/red/green 调色板，防止误用。
 */
export default {
  darkMode: 'class',
  content: ['./index.html', './src/**/*.{vue,js}'],
  theme: {
    extend: {
      colors: {
        canvas: 'var(--bg)',

        surface: {
          DEFAULT: 'var(--surface)',
          2: 'var(--surface2)',
          3: 'var(--surface3)',
        },

        // 文字三级层次（ink / ink-2 / ink-3）
        ink: {
          DEFAULT: 'var(--text)',
          2: 'var(--text2)',
          3: 'var(--text3)',
        },

        line: {
          DEFAULT: 'var(--border)',
          2: 'var(--border2)',
        },

        accent: {
          DEFAULT: 'var(--accent)',
          soft: 'var(--accentSoft)',
          text: 'var(--accentText)',
        },

        // 语义色：只用于表达含义，不做装饰
        urgent: { DEFAULT: 'var(--red)', soft: 'var(--redSoft)' },   // 距截止 ≤ 3 天
        soon: { DEFAULT: 'var(--amber)', soft: 'var(--amberSoft)' }, // 距截止 ≤ 7 天
        ok: { DEFAULT: 'var(--green)', soft: 'var(--greenSoft)' },   // 健康 / 成功

        // 分类标签配色（固定映射，不可随意扩展 —— 见 DESIGN.md 9.3）
        cat: {
          blue: 'var(--blue)',
          'blue-soft': 'var(--blueSoft)',
          violet: 'var(--violet)',
          'violet-soft': 'var(--violetSoft)',
          slate: 'var(--slate)',
          'slate-soft': 'var(--slateSoft)',
          teal: 'var(--teal)',
          'teal-soft': 'var(--tealSoft)',
          green: 'var(--green)',
          'green-soft': 'var(--greenSoft)',
          amber: 'var(--amber)',
          'amber-soft': 'var(--amberSoft)',
          red: 'var(--red)',
          'red-soft': 'var(--redSoft)',
        },
      },

      fontFamily: {
        sans: [
          'PingFang SC',
          'Microsoft YaHei UI',
          'Microsoft YaHei',
          'Hiragino Sans GB',
          'system-ui',
          '-apple-system',
          'Segoe UI',
          'sans-serif',
        ],
      },

      boxShadow: {
        card: 'var(--shadow)',
        drawer: 'var(--shadowLg)',
      },

      transitionTimingFunction: {
        drawer: 'cubic-bezier(.32,.72,.35,1)',
      },

      transitionDuration: {
        drawer: '240ms',
      },
    },
  },
  plugins: [],
}
