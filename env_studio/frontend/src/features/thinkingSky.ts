/** 最高档的星空和像素猫沿轨道横穿一次，时间 t 按原画的每秒 60 帧换算。 */
export function thinkingSky(ctx: CanvasRenderingContext2D) {
  const layer = document.createElement('canvas')
  layer.width = 256
  layer.height = 144
  const sprite = layer.getContext('2d')!
  const flight = { tail: 315, fade: 196, drift: 1.147 }
  const rail = { left: 131, right: 608 }
  function rect(x: number, y: number, width: number, height: number, color: string | CanvasGradient) {
    ctx.fillStyle = color
    ctx.fillRect(x, y, width, height)
  }
  function stars(t: number) {
    const drift = ((t - 207) * flight.drift) % 206.4
    const white = '#f3faff'
    for (let x = 131 - drift - 206.4; x < rail.right; x += 206.4) {
      for (const [dx, y] of [[113.5, 477], [200.5, 470.4]]) {
        rect(x + dx - 4.8, y - 1.6, 9.6, 3.2, white)
        rect(x + dx - 1.6, y - 4.8, 3.2, 9.6, white)
      }
      for (const [dx, dy] of [[0, 0], [6.4, 0], [-6.4, 0], [0, 6.4], [0, -6.4]]) {
        rect(x + 57 + dx, 491.2 + dy, 3.2, 3.2, white)
      }
      for (const [dx, y] of [[11,462],[95,472],[147,465],[176,478],[118,488],[18,498]]) {
        rect(x + dx, y, 3.2, 3.2, '#aecaffb0')
      }
      rect(x + 25, 498, 3.2, 3.2, white)
      rect(x + 157, 494.5, 3.2, 3.2, white)
    }
  }

  function rainbow(x: number, t: number) {
    const bands = ['#ed0011', '#ff9c15', '#fffc13', '#57fc1a', '#13a7ff', '#6022f7']
    const step = 19.4, edge = x - flight.tail
    if (x < rail.left || edge > rail.right) return
    ctx.save()
    for (let i = 0; i < bands.length; i++) {
      const color = bands[i]
      const fill = ctx.createLinearGradient(edge, 0, x, 0)
      fill.addColorStop(0, color + '00')
      fill.addColorStop(flight.fade / flight.tail, color)
      fill.addColorStop(1, color)
      const phase = Math.floor((t - 1) / 9) % 2
      for (let k = 0; k < 17; k++) {
        const y = 459.25 + 6.46 * i + ((k + phase) % 2) * 3.2
        rect(x - (k + 1) * step, y, step + .38, 6.72, fill)
      }
    }
    ctx.restore()
  }
  function courier(x: number, t: number) {
    if (x < 38 || x > rail.right + 25) return
    sprite.setTransform(2, 0, 0, 2, 0, 0)
    sprite.clearRect(0, 0, 128, 72)
    sprite.translate(24, 4)
    sprite.scale(3.2, 3.2)
    const ink = '#08091a', fur = '#b8acbd', light = '#f9e4d4'
    const step = Math.floor(t / 4) % 6
    const px = (x: number, y: number, w = 1, h = 1, c = ink) => {
      sprite.fillStyle = c
      sprite.fillRect(x, y, w, h)
    }
    const box = (x: number, y: number, w: number, h: number, c: string) => {
      px(x + 1, y, w - 2, h, c); px(x, y + 1, w, h - 2, c)
    }
    const tail = [-2, -1, 0, 1, 1, -1][step]
    for (const [w,c] of [[3,ink], [1,fur]] as const) {
      for (let i = 0; i < 6; i++) {
        px(-i - (w - 1) / 2, 10 + Math.round(tail * i / 5) - (w - 1) / 2, w, w, c)
      }
    }
    for (let i = 0; i < 4; i++) {
      const foot = [2,7,16,21][i] + [0,1,1,0,-1,-1][step]
      box(foot, 16, 4, 4, ink); px(foot + 1, 17, 2, 2, fur)
    }
    box(0, 0, 21, 18, ink)
    box(1, 1, 19, 16, light)
    box(2, 2, 17, 14, '#f398e8')
    for (const [dx,dy] of [[4,4],[9,2],[15,4],[3,9],[6,13],[11,12],[4,14],[12,6]]) px(dx,dy,1,1,'#be51a1')
    px(7, 5, 1, 6, '#fff2bb'); px(5, 7, 5, 2, '#fff2bb'); px(6, 6, 3, 4, '#fff2bb'); px(7,7,1,2,'#fff')
    sprite.translate(12 + (step === 1 || step === 2 ? 1 : 0), 5 + (step < 3 ? 0 : 1))
    const face = [
      '.##..........##.',
      '.#g##......##g#.',
      '.#ppg######gpp#.',
      '.#pggggggggggp#.',
      '#gggggggggggggg#',
      '#gggw#ggggw#ggg#',
      '#ggg##gggg##ggg#',
      '#gppggg##gggppg#',
      '#gppg#gwwg#gppg#',
      '.#ggwg####gwgg#.',
      '..#ggwwwwwwgg#..',
      '...##########...'
    ]
    const coat: Record<string, string> = {g:fur,p:'#fa9cb6',w:'#fff5ef','#':ink}
    for (let y = 0; y < face.length; y++) {
      for (let i = 0; i < face[y].length; i++) {
        const color = coat[face[y][i]]
        if (color) px(i, y, 1.05, 1.05, color)
      }
    }
    // 尾巴和头先后穿过两端的渐隐区，避免整只猫突然消失。
    const left = Math.round(x) - 24
    sprite.setTransform(2, 0, 0, 2, 0, 0)
    sprite.globalCompositeOperation = 'destination-in'
    const mask = sprite.createLinearGradient(131 - left, 0, rail.right - left, 0)
    mask.addColorStop(0, 'transparent')
    mask.addColorStop(.05, '#000')
    mask.addColorStop(.93, '#000')
    mask.addColorStop(1, 'transparent')
    sprite.fillStyle = mask
    sprite.fillRect(0, 0, 128, 72)
    sprite.globalCompositeOperation = 'source-over'
    ctx.drawImage(layer, left, 446, 128, 72)
  }

  return (width: number, age: number, opacity: number, foreground: boolean) => {
    rail.right = rail.left + width
    ctx.save()
    ctx.globalAlpha = opacity
    if (foreground) {
      const x = 36 + age * (width + 95) / 136
      ctx.save()
      ctx.beginPath(); ctx.roundRect(rail.left, 456, width, 52, 26); ctx.clip()
      rainbow(x, age)
      ctx.restore()
      ctx.beginPath(); ctx.rect(rail.left, 440, width, 84); ctx.clip()
      courier(x, age)
      ctx.restore()
      return
    }
    ctx.beginPath(); ctx.roundRect(rail.left, 456, width, 52, 26); ctx.clip()
    const night = ctx.createLinearGradient(rail.left, 0, rail.right, 0)
    night.addColorStop(0, '#052960')
    night.addColorStop(.33, '#052b6c')
    night.addColorStop(.67, '#11266e')
    night.addColorStop(1, '#28166c')
    rect(rail.left, 456, width, 52, night)
    stars(age)
    ctx.restore()
  }
}
