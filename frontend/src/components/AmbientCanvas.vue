<script setup>
/**
 * 网页级全景星空与极光银河渲染引擎（Canvas 2D）。
 *
 * 视觉层次：
 *   1. 深空夜幕 / 晨曦苍穹渐变天顶
 *   2. 预烘焙离屏银河系光带（~520 颗高斯聚簇星云微粒 + 星尘暗带，零每帧开销）
 *   3. 流动极光丝带幕布（Aurora Silk Ribbons）
 *   4. 220+ 多光谱恒星场（蓝白/钻石白/香槟金，含异步真实闪烁与一级亮星衍射星芒）
 *   5. 边角手绘几何星座连线图 + 精密星盘轨道弧
 *   6. 定期与交互触发的渐变曳光流星 + 尾迹火星
 *   7. 鼠标互动星座引力网 + 点击星尘涟漪火花
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useSettingsStore } from '@/stores/settings'

const settings = useSettingsStore()
const canvasRef = ref(null)

const isMinimal = computed(() => settings.visualPreset === 'minimal')

let ctx = null
let mwCanvas = null // 离屏预渲染银河画布（避免每帧重算 500+ 微星）
let rafId = 0
let width = 0
let height = 0
let dpr = 1
let time = 0
let meteorTimer = 0.45

const pointer = {
  x: -9999,
  y: -9999,
  active: false,
  parallaxX: 0,
  parallaxY: 0,
}

let stars = []
let motes = []
const meteors = []
const ripples = []
const sparks = []

// 恒星光谱颜色：O/B蓝白、A纯白、F/G暖金、K淡琥珀、紫红星云
const STAR_COLORS_DARK = [
  { r: 255, g: 255, b: 255 },
  { r: 224, g: 242, b: 254 },
  { r: 186, g: 230, b: 253 },
  { r: 254, g: 243, b: 199 },
  { r: 253, g: 230, b: 138 },
  { r: 199, g: 210, b: 254 },
  { r: 245, g: 208, b: 254 },
]

const STAR_COLORS_LIGHT = [
  { r: 79, g: 70, b: 229 },
  { r: 14, g: 165, b: 233 },
  { r: 124, g: 58, b: 237 },
  { r: 217, g: 119, b: 6 },
  { r: 236, g: 72, b: 153 },
  { r: 15, g: 118, b: 110 },
]

const BURST_PALETTE = [
  { r: 129, g: 140, b: 248 },
  { r: 34, g: 211, b: 238 },
  { r: 192, g: 132, b: 252 },
  { r: 251, g: 191, b: 36 },
  { r: 52, g: 211, b: 153 },
]

// 艺术星座定义：分布于视口四周留白处，与玻璃卡片形成天文馆级空间构图
const CONSTELLATIONS = [
  // 左上：仙后座 W 形星链
  {
    pts: [
      [0.035, 0.14],
      [0.068, 0.21],
      [0.105, 0.165],
      [0.14, 0.235],
      [0.18, 0.155],
    ],
    edges: [[0, 1], [1, 2], [2, 3], [3, 4]],
    alphaIdx: 2,
  },
  // 右上：天鹅座展翼星阵
  {
    pts: [
      [0.86, 0.13],
      [0.905, 0.19],
      [0.955, 0.15],
      [0.895, 0.265],
      [0.84, 0.22],
      [0.945, 0.25],
    ],
    edges: [[0, 1], [1, 2], [1, 3], [4, 1], [1, 5]],
    alphaIdx: 1,
  },
  // 左下：航行三角星弧
  {
    pts: [
      [0.03, 0.72],
      [0.075, 0.81],
      [0.045, 0.90],
      [0.115, 0.875],
    ],
    edges: [[0, 1], [1, 2], [1, 3], [2, 3]],
    alphaIdx: 1,
  },
  // 右下：天琴座菱形尾星
  {
    pts: [
      [0.89, 0.74],
      [0.935, 0.785],
      [0.915, 0.86],
      [0.87, 0.825],
      [0.96, 0.89],
    ],
    edges: [[0, 1], [1, 2], [2, 3], [3, 0], [2, 4]],
    alphaIdx: 0,
  },
]

function buildMilkyWayCache() {
  const preset = settings.visualPreset
  if (!width || !height || preset === 'minimal') {
    mwCanvas = null
    return
  }

  const dark = settings.isDark
  const pad = 90
  const cw = width + pad * 2
  const ch = height + pad * 2

  if (!mwCanvas) mwCanvas = document.createElement('canvas')
  mwCanvas.width = cw
  mwCanvas.height = ch
  const mctx = mwCanvas.getContext('2d')
  if (!mctx) return
  mctx.clearRect(0, 0, cw, ch)

  // 斜向银河坐标系（从左下贯通至右上）
  mctx.save()
  mctx.translate(cw * 0.5, ch * 0.52)
  mctx.rotate(-0.52) // ~ -30° 对角线

  const span = Math.hypot(cw, ch) * 1.15
  const bandH = Math.min(cw, ch) * 0.36

  // 银河漫射核心星云带
  const cloudStops = dark
    ? [
        { y: -bandH * 0.15, r: bandH * 1.1, col: 'rgba(67, 56, 202, 0.17)' },
        { y: 0, r: bandH * 0.85, col: 'rgba(124, 58, 237, 0.14)' },
        { y: bandH * 0.12, r: bandH * 0.75, col: 'rgba(14, 165, 233, 0.13)' },
        { y: -bandH * 0.05, r: bandH * 0.45, col: 'rgba(245, 158, 11, 0.065)' },
      ]
    : [
        { y: -bandH * 0.12, r: bandH * 1.1, col: 'rgba(99, 102, 241, 0.11)' },
        { y: 0, r: bandH * 0.82, col: 'rgba(168, 85, 247, 0.085)' },
        { y: bandH * 0.1, r: bandH * 0.72, col: 'rgba(56, 189, 248, 0.10)' },
      ]

  for (const cl of cloudStops) {
    const g = mctx.createLinearGradient(0, cl.y - cl.r, 0, cl.y + cl.r)
    g.addColorStop(0, 'rgba(0,0,0,0)')
    g.addColorStop(0.5, cl.col)
    g.addColorStop(1, 'rgba(0,0,0,0)')
    mctx.fillStyle = g
    mctx.fillRect(-span * 0.5, cl.y - cl.r, span, cl.r * 2)
  }

  // 银河中心暗尘裂隙（提升真实天文立体感）
  if (dark) {
    const dust = mctx.createLinearGradient(0, -bandH * 0.25, 0, bandH * 0.25)
    dust.addColorStop(0, 'rgba(4, 7, 20, 0)')
    dust.addColorStop(0.5, 'rgba(3, 5, 15, 0.36)')
    dust.addColorStop(1, 'rgba(4, 7, 20, 0)')
    mctx.fillStyle = dust
    mctx.fillRect(-span * 0.45, -bandH * 0.25, span * 0.9, bandH * 0.5)
  }

  // 高斯分布 520 颗银河密集星团微星（一次性绘制到离屏缓存，每帧零消耗）
  const clusterCount = preset === 'matrix' ? 420 : 540
  const pal = dark ? STAR_COLORS_DARK : STAR_COLORS_LIGHT
  for (let i = 0; i < clusterCount; i++) {
    // 盒式近似正态分布 Box-Muller 集中于银心轴线
    const u1 = Math.max(0.0001, Math.random())
    const u2 = Math.random()
    const gaussian = Math.sqrt(-2 * Math.log(u1)) * Math.cos(2 * Math.PI * u2)
    const sx = (Math.random() - 0.5) * span * 0.92
    const sy = gaussian * (bandH * 0.38) + Math.sin(sx * 0.004) * 24
    const size = Math.random() < 0.12 ? 1.15 : 0.45 + Math.random() * 0.55
    const c = pal[Math.floor(Math.random() * pal.length)]
    const a = (dark ? 0.22 + Math.random() * 0.62 : 0.14 + Math.random() * 0.35) * Math.exp(-(sy * sy) / (bandH * bandH * 0.9))

    mctx.fillStyle = `rgba(${c.r},${c.g},${c.b}, ${a.toFixed(3)})`
    mctx.beginPath()
    mctx.arc(sx, sy, size, 0, Math.PI * 2)
    mctx.fill()
  }

  mctx.restore()
}

function buildSkyEntities() {
  const preset = settings.visualPreset
  if (preset === 'minimal') {
    stars = []
    motes = []
    return
  }

  const dark = settings.isDark
  const pal = dark ? STAR_COLORS_DARK : STAR_COLORS_LIGHT
  const starTotal = preset === 'aurora' ? 190 : 240

  stars = Array.from({ length: starTotal }, (_, idx) => {
    const tierRoll = Math.random()
    const isHero = idx < 10 || tierRoll > 0.965
    const isMed = !isHero && tierRoll > 0.72
    const c = pal[Math.floor(Math.random() * pal.length)]
    return {
      nx: Math.random(),
      ny: Math.random(),
      z: isHero ? 0.95 : isMed ? 0.6 : 0.25 + Math.random() * 0.3,
      radius: isHero ? 1.7 + Math.random() * 0.9 : isMed ? 0.95 + Math.random() * 0.55 : 0.45 + Math.random() * 0.55,
      color: c,
      baseAlpha: isHero ? 0.85 : isMed ? 0.55 + Math.random() * 0.3 : 0.25 + Math.random() * 0.45,
      phase: Math.random() * Math.PI * 2,
      twinkleSpeed: isHero ? 1.4 + Math.random() : 0.8 + Math.random() * 2.2,
      isHero,
      rot: Math.random() * Math.PI * 0.25,
    }
  })

  // 互动漂浮星尘粒子（支持鼠标引力牵引与星座网）
  const moteTotal = preset === 'matrix' ? 85 : preset === 'aurora' ? 42 : 56
  motes = Array.from({ length: moteTotal }, () => {
    const c = pal[Math.floor(Math.random() * pal.length)]
    const z = 0.4 + Math.random() * 0.75
    return {
      x: Math.random() * Math.max(width, 1280),
      y: Math.random() * Math.max(height, 800),
      z,
      vx: (Math.random() - 0.5) * 0.28 * z,
      vy: (-0.12 - Math.random() * 0.16) * z,
      radius: (1.0 + Math.random() * 1.4) * z,
      color: c,
      alpha: 0.45 + Math.random() * 0.4,
      phase: Math.random() * Math.PI * 2,
    }
  })
}

function spawnMeteor(customX = null, customY = null) {
  if (settings.visualPreset === 'minimal' || !width || !height) return
  const fromLeft = Math.random() < 0.75
  const startX = customX ?? (fromLeft ? width * (0.05 + Math.random() * 0.55) : width * (0.35 + Math.random() * 0.55))
  const startY = customY ?? height * (0.02 + Math.random() * 0.28)
  const angle = fromLeft ? 0.46 + (Math.random() - 0.5) * 0.14 : Math.PI - 0.46 + (Math.random() - 0.5) * 0.14
  const speed = 13 + Math.random() * 9
  const dark = settings.isDark

  meteors.push({
    x: startX,
    y: startY,
    vx: Math.cos(angle) * speed,
    vy: Math.sin(angle) * speed,
    length: 110 + Math.random() * 95,
    life: 0,
    maxLife: 34 + Math.random() * 20,
    color: dark ? '#67e8f9' : '#4f46e5',
    headColor: dark ? '#ffffff' : '#0ea5e9',
  })
}

function spawnBurst(x, y, accent = false) {
  if (settings.visualPreset === 'minimal') return
  const c0 = BURST_PALETTE[accent ? 4 : 1]
  ripples.push({
    x,
    y,
    r: 6,
    maxR: accent ? 165 : 115,
    alpha: settings.isDark ? 0.65 : 0.45,
    color: c0,
  })
  const n = accent ? 20 : 12
  for (let i = 0; i < n; i++) {
    const ang = (Math.PI * 2 * i) / n + (Math.random() - 0.5) * 0.35
    const spd = (1.6 + Math.random() * 3.1) * (accent ? 1.25 : 1)
    const c = BURST_PALETTE[i % BURST_PALETTE.length]
    sparks.push({
      x,
      y,
      vx: Math.cos(ang) * spd,
      vy: Math.sin(ang) * spd,
      life: 1,
      decay: 0.018 + Math.random() * 0.015,
      size: 1.4 + Math.random() * 2.0,
      color: c,
    })
  }
  if (accent) spawnMeteor(x * 0.85, Math.max(20, y * 0.35))
  if (sparks.length > 140) sparks.splice(0, sparks.length - 140)
}

function resizeCanvas() {
  const canvas = canvasRef.value
  if (!canvas) return
  width = window.innerWidth
  height = window.innerHeight
  dpr = Math.min(window.devicePixelRatio || 1, 2)
  canvas.width = Math.floor(width * dpr)
  canvas.height = Math.floor(height * dpr)
  canvas.style.width = `${width}px`
  canvas.style.height = `${height}px`
  ctx = canvas.getContext('2d')
  if (ctx) ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
  buildMilkyWayCache()
  if (!stars.length && settings.visualPreset !== 'minimal') buildSkyEntities()
}

function drawSkyGradientAndHorizon(dark) {
  if (dark) {
    const sky = ctx.createLinearGradient(0, 0, width * 0.35, height)
    sky.addColorStop(0, '#02040e')
    sky.addColorStop(0.45, '#070b1f')
    sky.addColorStop(1, '#090e26')
    ctx.fillStyle = sky
    ctx.fillRect(0, 0, width, height)

    // 深空星云辉光
    const glow1 = ctx.createRadialGradient(
      width * 0.18 + pointer.parallaxX,
      height * 0.14 + pointer.parallaxY,
      10,
      width * 0.18 + pointer.parallaxX,
      height * 0.14 + pointer.parallaxY,
      width * 0.5
    )
    glow1.addColorStop(0, 'rgba(79, 70, 229, 0.22)')
    glow1.addColorStop(0.5, 'rgba(109, 40, 217, 0.08)')
    glow1.addColorStop(1, 'rgba(0, 0, 0, 0)')
    ctx.fillStyle = glow1
    ctx.fillRect(0, 0, width, height)

    const glow2 = ctx.createRadialGradient(
      width * 0.84 - pointer.parallaxX,
      height * 0.78 - pointer.parallaxY,
      10,
      width * 0.84 - pointer.parallaxX,
      height * 0.78 - pointer.parallaxY,
      width * 0.48
    )
    glow2.addColorStop(0, 'rgba(6, 182, 212, 0.18)')
    glow2.addColorStop(0.55, 'rgba(236, 72, 153, 0.05)')
    glow2.addColorStop(1, 'rgba(0, 0, 0, 0)')
    ctx.fillStyle = glow2
    ctx.fillRect(0, 0, width, height)
  } else {
    // 晨曦星昼：上层清透暮蓝穹顶融向珠光地平线，让星辰与星座清晰可读
    const sky = ctx.createLinearGradient(0, 0, width * 0.3, height)
    sky.addColorStop(0, '#dce6ff')
    sky.addColorStop(0.48, '#edf1ff')
    sky.addColorStop(1, '#ecfeff')
    ctx.fillStyle = sky
    ctx.fillRect(0, 0, width, height)

    const glow = ctx.createRadialGradient(
      width * 0.82 - pointer.parallaxX,
      height * 0.18 + pointer.parallaxY,
      10,
      width * 0.82 - pointer.parallaxX,
      height * 0.18 + pointer.parallaxY,
      width * 0.52
    )
    glow.addColorStop(0, 'rgba(129, 140, 248, 0.18)')
    glow.addColorStop(0.55, 'rgba(56, 189, 248, 0.09)')
    glow.addColorStop(1, 'rgba(255, 255, 255, 0)')
    ctx.fillStyle = glow
    ctx.fillRect(0, 0, width, height)
  }
}

function drawAuroraRibbons(dark) {
  const preset = settings.visualPreset
  if (preset === 'minimal' || preset === 'matrix') return

  const ribbons =
    preset === 'aurora'
      ? [
          { yFrac: 0.24, amp: 56, freq: 0.0024, speed: 0.55, thick: 155, c1: [99, 102, 241], c2: [34, 211, 238] },
          { yFrac: 0.54, amp: 66, freq: 0.0019, speed: -0.4, thick: 180, c1: [168, 85, 247], c2: [244, 114, 182] },
          { yFrac: 0.78, amp: 44, freq: 0.0027, speed: 0.34, thick: 140, c1: [20, 184, 166], c2: [56, 189, 248] },
        ]
      : [
          { yFrac: 0.2, amp: 44, freq: 0.0024, speed: 0.4, thick: 130, c1: [99, 102, 241], c2: [34, 211, 238] },
          { yFrac: 0.68, amp: 52, freq: 0.002, speed: -0.3, thick: 145, c1: [168, 85, 247], c2: [56, 189, 248] },
        ]

  ctx.save()
  ctx.globalCompositeOperation = dark ? 'screen' : 'multiply'
  const alphaTop = dark ? (preset === 'aurora' ? 0.18 : 0.12) : preset === 'aurora' ? 0.11 : 0.075

  for (let r = 0; r < ribbons.length; r++) {
    const rb = ribbons[r]
    const yBase = height * rb.yFrac + pointer.parallaxY * (r % 2 === 0 ? 0.55 : -0.4)
    const grad = ctx.createLinearGradient(0, yBase - rb.thick, width, yBase + rb.thick)
    grad.addColorStop(0, `rgba(${rb.c1[0]},${rb.c1[1]},${rb.c1[2]}, 0)`)
    grad.addColorStop(0.3, `rgba(${rb.c1[0]},${rb.c1[1]},${rb.c1[2]}, ${alphaTop})`)
    grad.addColorStop(0.7, `rgba(${rb.c2[0]},${rb.c2[1]},${rb.c2[2]}, ${alphaTop * 0.9})`)
    grad.addColorStop(1, `rgba(${rb.c2[0]},${rb.c2[1]},${rb.c2[2]}, 0)`)

    ctx.beginPath()
    const step = Math.max(48, Math.floor(width / 22))
    for (let x = -40; x <= width + 60; x += step) {
      const wave =
        Math.sin(x * rb.freq + time * rb.speed + r * 1.7) * rb.amp +
        Math.cos(x * rb.freq * 0.55 - time * rb.speed * 0.7) * (rb.amp * 0.45)
      const y = yBase + wave
      if (x === -40) ctx.moveTo(x, y)
      else ctx.lineTo(x, y)
    }
    ctx.lineWidth = rb.thick
    ctx.lineCap = 'round'
    ctx.strokeStyle = grad
    ctx.stroke()
  }
  ctx.restore()
}

function drawDiffractionStar(x, y, size, colorRgb, alpha, rot = 0) {
  ctx.save()
  ctx.translate(x, y)
  ctx.rotate(rot)

  // 光晕核
  const haloR = size * 2.6
  const g = ctx.createRadialGradient(0, 0, 0, 0, 0, haloR)
  g.addColorStop(0, `rgba(${colorRgb.r},${colorRgb.g},${colorRgb.b}, ${alpha.toFixed(3)})`)
  g.addColorStop(0.35, `rgba(${colorRgb.r},${colorRgb.g},${colorRgb.b}, ${(alpha * 0.35).toFixed(3)})`)
  g.addColorStop(1, `rgba(${colorRgb.r},${colorRgb.g},${colorRgb.b}, 0)`)
  ctx.fillStyle = g
  ctx.beginPath()
  ctx.arc(0, 0, haloR, 0, Math.PI * 2)
  ctx.fill()

  // 锐利十字天文衍射星芒
  ctx.fillStyle = `rgba(${colorRgb.r},${colorRgb.g},${colorRgb.b}, ${Math.min(1, alpha * 1.15).toFixed(3)})`
  ctx.beginPath()
  const core = size * 0.14
  const arm = size * 1.55
  ctx.moveTo(0, -arm)
  ctx.quadraticCurveTo(core, -core, arm, 0)
  ctx.quadraticCurveTo(core, core, 0, arm)
  ctx.quadraticCurveTo(-core, core, -arm, 0)
  ctx.quadraticCurveTo(-core, -core, 0, -arm)
  ctx.fill()

  ctx.restore()
}

function drawStarfield(dark) {
  if (!stars.length) return
  // 缓慢自转天穹微移（让真实恒星有天文穹顶缓慢运行感）
  const driftX = Math.sin(time * 0.04) * 14
  const driftY = Math.cos(time * 0.03) * 8

  for (let i = 0; i < stars.length; i++) {
    const s = stars[i]
    const sx = ((s.nx * width + driftX * s.z + pointer.parallaxX * s.z * 0.55) % (width + 40) + width + 40) % (width + 40) - 20
    const sy = ((s.ny * height + driftY * s.z + pointer.parallaxY * s.z * 0.55) % (height + 40) + height + 40) % (height + 40) - 20

    // 非对称闪烁波：平缓亮度 + 偶发晶芒脉冲
    const wave = Math.sin(time * s.twinkleSpeed + s.phase)
    const twinkle = 0.62 + 0.38 * wave + (wave > 0.92 ? 0.25 : 0)
    const alpha = Math.min(1, s.baseAlpha * twinkle * (dark ? 1 : 0.72))

    if (s.isHero) {
      drawDiffractionStar(sx, sy, s.radius * 2.3, s.color, alpha, s.rot + time * 0.05)
    } else {
      ctx.fillStyle = `rgba(${s.color.r},${s.color.g},${s.color.b}, ${alpha.toFixed(3)})`
      ctx.beginPath()
      ctx.arc(sx, sy, s.radius, 0, Math.PI * 2)
      ctx.fill()
    }
  }
}

function drawConstellationsAndAstrolabe(dark) {
  const preset = settings.visualPreset
  if (preset === 'minimal') return

  const px = pointer.parallaxX * 0.45
  const py = pointer.parallaxY * 0.45

  // 1. 天体星盘辅助轨道弧线
  if (preset === 'nebula' || preset === 'matrix') {
    const cx = width * 0.5 + px * 0.8
    const cy = height * 0.48 + py * 0.8
    const baseR = Math.min(width, height) * 0.45

    ctx.save()
    ctx.strokeStyle = dark ? 'rgba(148, 163, 184, 0.075)' : 'rgba(79, 70, 229, 0.075)'
    ctx.lineWidth = 1
    ctx.beginPath()
    ctx.arc(cx, cy, baseR * 1.2, 0, Math.PI * 2)
    ctx.stroke()

    ctx.save()
    ctx.translate(cx, cy)
    ctx.rotate(time * 0.035)
    ctx.setLineDash([3, 14])
    ctx.beginPath()
    ctx.arc(0, 0, baseR * 0.86, 0, Math.PI * 2)
    ctx.stroke()
    ctx.setLineDash([])
    ctx.strokeStyle = dark ? 'rgba(103, 232, 249, 0.16)' : 'rgba(14, 165, 233, 0.15)'
    ctx.lineWidth = 1.4
    ctx.beginPath()
    ctx.arc(0, 0, baseR * 0.86, 0.3, 1.35)
    ctx.stroke()
    ctx.restore()
    ctx.restore()
  }

  // 2. 四角固定艺术星座连线图（在玻璃卡外沿展现真实星图魅力）
  const lineCol = dark ? 'rgba(165, 180, 252, 0.24)' : 'rgba(79, 70, 229, 0.2)'
  const ringCol = dark ? 'rgba(103, 232, 249, 0.22)' : 'rgba(14, 165, 233, 0.22)'
  const starRgb = dark ? { r: 224, g: 242, b: 254 } : { r: 67, g: 56, b: 202 }

  ctx.save()
  for (let cIdx = 0; cIdx < CONSTELLATIONS.length; cIdx++) {
    const con = CONSTELLATIONS[cIdx]
    const pts = con.pts.map(([nx, ny]) => [nx * width + px * 0.7, ny * height + py * 0.7])

    // 星座连线
    ctx.strokeStyle = lineCol
    ctx.lineWidth = 0.85
    ctx.beginPath()
    for (const [a, b] of con.edges) {
      ctx.moveTo(pts[a][0], pts[a][1])
      ctx.lineTo(pts[b][0], pts[b][1])
    }
    ctx.stroke()

    // 星座恒星节点
    for (let i = 0; i < pts.length; i++) {
      const [sx, sy] = pts[i]
      const isAlpha = i === con.alphaIdx
      const pulse = 0.76 + Math.sin(time * 1.5 + cIdx + i) * 0.24
      if (isAlpha) {
        ctx.strokeStyle = ringCol
        ctx.lineWidth = 0.8
        ctx.beginPath()
        ctx.arc(sx, sy, 7.5, 0, Math.PI * 2)
        ctx.stroke()
        drawDiffractionStar(sx, sy, 3.6, starRgb, 0.9 * pulse, 0.15)
      } else {
        drawDiffractionStar(sx, sy, 2.2, starRgb, 0.75 * pulse, 0)
      }
    }
  }
  ctx.restore()
}

function drawInteractiveMotes(dark) {
  const preset = settings.visualPreset
  if (preset === 'minimal' || !motes.length) return

  const maxLinkDist = preset === 'matrix' ? 132 : 98
  const mouseDist = 195
  const pts = new Array(motes.length)

  for (let i = 0; i < motes.length; i++) {
    const m = motes[i]
    m.x += m.vx
    m.y += m.vy
    m.phase += 0.02

    if (m.x < -30) m.x = width + 30
    else if (m.x > width + 30) m.x = -30
    if (m.y < -30) {
      m.y = height + 30
      m.x = Math.random() * width
    }

    let sx = m.x + pointer.parallaxX * m.z
    let sy = m.y + pointer.parallaxY * m.z

    if (pointer.active) {
      const dx = pointer.x - sx
      const dy = pointer.y - sy
      const d2 = dx * dx + dy * dy
      if (d2 < mouseDist * mouseDist && d2 > 4) {
        const d = Math.sqrt(d2)
        const pull = (1 - d / mouseDist) * 14 * m.z
        sx += (dx / d) * pull
        sy += (dy / d) * pull
      }
    }
    pts[i] = { x: sx, y: sy, m, alpha: m.alpha * (0.72 + Math.sin(m.phase) * 0.28) }
  }

  ctx.save()
  ctx.lineWidth = preset === 'matrix' ? 0.9 : 0.7
  for (let i = 0; i < pts.length; i++) {
    const a = pts[i]
    let dMouseA = 9999
    if (pointer.active) dMouseA = Math.hypot(pointer.x - a.x, pointer.y - a.y)
    const aNearMouse = dMouseA < mouseDist

    if (aNearMouse) {
      const c = a.m.color
      const tAlpha = (1 - dMouseA / mouseDist) * (dark ? 0.44 : 0.3)
      ctx.strokeStyle = `rgba(${c.r},${c.g},${c.b}, ${tAlpha.toFixed(3)})`
      ctx.beginPath()
      ctx.moveTo(a.x, a.y)
      ctx.lineTo(pointer.x, pointer.y)
      ctx.stroke()
    }

    for (let j = i + 1; j < pts.length; j++) {
      const b = pts[j]
      const dx = a.x - b.x
      const dy = a.y - b.y
      const distSq = dx * dx + dy * dy
      const limit = aNearMouse ? maxLinkDist * 1.45 : maxLinkDist
      if (distSq < limit * limit) {
        const dist = Math.sqrt(distSq)
        const baseOp = preset === 'matrix' ? (dark ? 0.2 : 0.14) : dark ? 0.1 : 0.075
        const op = (1 - dist / limit) * baseOp * (aNearMouse ? 1.85 : 1)
        const c = a.m.color
        ctx.strokeStyle = `rgba(${c.r},${c.g},${c.b}, ${Math.min(0.45, op).toFixed(3)})`
        ctx.beginPath()
        ctx.moveTo(a.x, a.y)
        ctx.lineTo(b.x, b.y)
        ctx.stroke()
      }
    }
  }
  ctx.restore()

  for (let i = 0; i < pts.length; i++) {
    const { x, y, m, alpha } = pts[i]
    const c = m.color
    const halo = ctx.createRadialGradient(x, y, 0, x, y, m.radius * 3.8)
    halo.addColorStop(0, `rgba(${c.r},${c.g},${c.b}, ${(alpha * 0.55).toFixed(3)})`)
    halo.addColorStop(1, `rgba(${c.r},${c.g},${c.b}, 0)`)
    ctx.fillStyle = halo
    ctx.beginPath()
    ctx.arc(x, y, m.radius * 3.8, 0, Math.PI * 2)
    ctx.fill()
  }
}

function updateAndDrawMeteors() {
  const preset = settings.visualPreset
  if (preset === 'minimal') return

  meteorTimer -= 0.016
  if (meteorTimer <= 0) {
    spawnMeteor()
    meteorTimer = preset === 'aurora' ? 1.2 + Math.random() * 1.4 : 2.8 + Math.random() * 2.6
  }

  for (let i = meteors.length - 1; i >= 0; i--) {
    const mt = meteors[i]
    mt.x += mt.vx
    mt.y += mt.vy
    mt.life += 1

    const progress = mt.life / mt.maxLife
    if (progress >= 1 || mt.x < -200 || mt.x > width + 200 || mt.y > height + 200) {
      meteors.splice(i, 1)
      continue
    }

    const fade = progress < 0.2 ? progress / 0.2 : Math.max(0, 1 - (progress - 0.2) / 0.8)
    const mag = Math.hypot(mt.vx, mt.vy)
    const tx = mt.x - (mt.vx / mag) * mt.length
    const ty = mt.y - (mt.vy / mag) * mt.length

    ctx.save()
    ctx.globalAlpha = fade
    const grad = ctx.createLinearGradient(mt.x, mt.y, tx, ty)
    grad.addColorStop(0, mt.headColor)
    grad.addColorStop(0.22, mt.color)
    grad.addColorStop(1, 'rgba(99, 102, 241, 0)')

    ctx.strokeStyle = grad
    ctx.lineWidth = 2.2
    ctx.lineCap = 'round'
    ctx.beginPath()
    ctx.moveTo(mt.x, mt.y)
    ctx.lineTo(tx, ty)
    ctx.stroke()

    // 流星耀斑头部
    const headHalo = ctx.createRadialGradient(mt.x, mt.y, 0, mt.x, mt.y, 8)
    headHalo.addColorStop(0, mt.headColor)
    headHalo.addColorStop(1, 'rgba(103, 232, 249, 0)')
    ctx.fillStyle = headHalo
    ctx.beginPath()
    ctx.arc(mt.x, mt.y, 8, 0, Math.PI * 2)
    ctx.fill()
    ctx.restore()
  }
}

function drawRipplesAndSparks() {
  for (let i = ripples.length - 1; i >= 0; i--) {
    const rp = ripples[i]
    rp.r += (rp.maxR - rp.r) * 0.08 + 1.2
    rp.alpha *= 0.93
    if (rp.alpha < 0.02 || rp.r >= rp.maxR) {
      ripples.splice(i, 1)
      continue
    }
    ctx.beginPath()
    ctx.arc(rp.x, rp.y, rp.r, 0, Math.PI * 2)
    ctx.strokeStyle = `rgba(${rp.color.r},${rp.color.g},${rp.color.b}, ${rp.alpha.toFixed(3)})`
    ctx.lineWidth = 1.5
    ctx.stroke()
  }

  for (let i = sparks.length - 1; i >= 0; i--) {
    const sp = sparks[i]
    sp.x += sp.vx
    sp.y += sp.vy
    sp.vx *= 0.95
    sp.vy *= 0.95
    sp.life -= sp.decay
    if (sp.life <= 0) {
      sparks.splice(i, 1)
      continue
    }
    const c = sp.color
    ctx.fillStyle = `rgba(${c.r},${c.g},${c.b}, ${sp.life.toFixed(3)})`
    ctx.beginPath()
    ctx.arc(sp.x, sp.y, sp.size * sp.life, 0, Math.PI * 2)
    ctx.fill()
  }
}

function frame() {
  if (document.hidden) {
    rafId = 0
    return
  }
  if (!ctx || !width || !height) {
    rafId = requestAnimationFrame(frame)
    return
  }

  time += 0.016

  const targetPx = pointer.active ? (pointer.x / width - 0.5) * -36 : Math.sin(time * 0.22) * 14
  const targetPy = pointer.active ? (pointer.y / height - 0.5) * -28 : Math.cos(time * 0.18) * 10
  pointer.parallaxX += (targetPx - pointer.parallaxX) * 0.06
  pointer.parallaxY += (targetPy - pointer.parallaxY) * 0.06

  const dark = settings.isDark
  drawSkyGradientAndHorizon(dark)

  // 从离屏缓冲高速合成银河带
  if (mwCanvas && settings.visualPreset !== 'minimal') {
    ctx.drawImage(mwCanvas, -90 + pointer.parallaxX * 0.25, -90 + pointer.parallaxY * 0.25)
  }

  drawAuroraRibbons(dark)
  drawStarfield(dark)
  drawConstellationsAndAstrolabe(dark)
  drawInteractiveMotes(dark)
  updateAndDrawMeteors()
  drawRipplesAndSparks()

  rafId = requestAnimationFrame(frame)
}

function startLoop() {
  if (!rafId && !document.hidden) rafId = requestAnimationFrame(frame)
}

function stopLoop() {
  if (rafId) {
    cancelAnimationFrame(rafId)
    rafId = 0
  }
}

function onPointerMove(e) {
  pointer.x = e.clientX
  pointer.y = e.clientY
  pointer.active = true
}

function onPointerLeave() {
  pointer.active = false
}

function onPointerDown(e) {
  spawnBurst(e.clientX, e.clientY, false)
}

function onCustomBurst(e) {
  const x = e.detail?.x ?? width * 0.5
  const y = e.detail?.y ?? height * 0.3
  spawnBurst(x, y, true)
}

function onVisibilityChange() {
  if (document.hidden) stopLoop()
  else startLoop()
}

watch(
  () => [settings.visualPreset, settings.isDark],
  () => {
    buildMilkyWayCache()
    buildSkyEntities()
    meteors.length = 0
    meteorTimer = 0.25
  }
)

onMounted(() => {
  resizeCanvas()
  buildSkyEntities()
  window.addEventListener('resize', resizeCanvas)
  window.addEventListener('pointermove', onPointerMove, { passive: true })
  window.addEventListener('pointerleave', onPointerLeave)
  window.addEventListener('pointerdown', onPointerDown, { passive: true })
  window.addEventListener('campus:burst', onCustomBurst)
  document.addEventListener('visibilitychange', onVisibilityChange)
  startLoop()
})

onBeforeUnmount(() => {
  stopLoop()
  window.removeEventListener('resize', resizeCanvas)
  window.removeEventListener('pointermove', onPointerMove)
  window.removeEventListener('pointerleave', onPointerLeave)
  window.removeEventListener('pointerdown', onPointerDown)
  window.removeEventListener('campus:burst', onCustomBurst)
  document.removeEventListener('visibilitychange', onVisibilityChange)
})
</script>

<template>
  <div class="pointer-events-none fixed inset-0 z-0 overflow-hidden">
    <canvas ref="canvasRef" class="block h-full w-full" />
    <!-- 静谧模式或轻量网格坐标线 -->
    <div
      class="bg-dot-matrix absolute inset-0 transition-opacity duration-500"
      :class="isMinimal ? 'opacity-90' : 'opacity-45'"
    />
  </div>
</template>
