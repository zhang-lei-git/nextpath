const colors = {line:'#dde9e2', muted:'#516761', ink:'#173e34', green:'#20785f', blue:'#58779b'}

Component({
  properties:{
    mode:{type:String,value:'score'},
    points:{type:Array,value:[]}
  },
  observers:{'points, mode'() { this.draw() }},
  lifetimes:{ready() { this.init() }},
  methods:{
    init() {
      this.createSelectorQuery().select('#chart').fields({node:true,size:true}).exec(([box]) => {
        if (!box?.node || !box.width || !box.height) return
        const scale = Math.min(wx.getWindowInfo().pixelRatio || 1, 3)
        box.node.width = box.width * scale
        box.node.height = box.height * scale
        this.ctx = box.node.getContext('2d')
        this.ctx.scale(scale, scale)
        this.width = box.width
        this.height = box.height
        this.draw()
      })
    },
    draw() {
      if (!this.ctx) return
      this.ctx.clearRect(0, 0, this.width, this.height)
      if (this.data.mode === 'radar') this.drawRadar()
      else this.drawLine()
    },
    choosePoint(event) {
      if (!this.locations?.length || this.data.mode === 'radar') return
      const detail = event.detail || {}
      const hit = event.changedTouches?.[0] || detail
      if (typeof hit.x !== 'number') return
      const nearest = this.locations.reduce((best, next) => Math.abs(next.x - hit.x) < Math.abs(best.x - hit.x) ? next : best)
      this.triggerEvent('select', {point:nearest.point})
    },
    drawLine() {
      const {ctx,width,height} = this
      const {points,mode} = this.data
      const rank = mode !== 'score'
      const values = points.map(point => point[rank ? mode + '_rank' : 'total_score'])
      const usable = values.filter(Number.isFinite)
      this.locations = []
      if (!usable.length) return
      const smallest = Math.min(...usable)
      const largest = Math.max(...usable)
      const step = Math.max(1, (largest - smallest) / 3)
      const min = Math.max(rank ? 1 : 0, smallest - step * .55)
      const max = largest + step * .55
      const left = rank ? 29 : 39
      const top = 15
      const bottom = height - 19
      const x = index => left + (width - left - 11) * (points.length === 1 ? .5 : .12 + .76 * index / (points.length - 1))
      const y = value => top + (bottom - top) * ((rank ? value - min : max - value) / (max - min || 1))
      ctx.font = '10px sans-serif'
      ctx.textAlign = 'right'
      for (const value of [...new Set([smallest, Math.round((smallest + largest) / 2), largest])]) {
        ctx.strokeStyle = colors.line
        ctx.beginPath()
        ctx.moveTo(left,y(value)); ctx.lineTo(width - 4,y(value)); ctx.stroke()
        ctx.fillStyle = colors.muted
        ctx.fillText(String(value),left - 5,y(value) + 3)
      }
      ctx.strokeStyle = rank ? colors.blue : colors.green
      ctx.lineWidth = 2
      ctx.beginPath()
      let connected = false
      values.forEach((value,index) => {
        if (!Number.isFinite(value)) { connected = false; return }
        if (connected) ctx.lineTo(x(index),y(value))
        else ctx.moveTo(x(index),y(value))
        connected = true
      })
      ctx.stroke()
      ctx.textAlign = 'center'
      values.forEach((value,index) => {
        ctx.fillStyle = colors.muted
        ctx.font = '10px sans-serif'
        ctx.fillText(points[index].label || '',x(index),height - 2)
        if (!Number.isFinite(value)) return
        ctx.fillStyle = rank ? colors.blue : colors.green
        ctx.beginPath(); ctx.arc(x(index),y(value),index === values.length - 1 ? 4 : 3,0,Math.PI * 2); ctx.fill()
        ctx.fillStyle = colors.ink
        ctx.font = '600 11px sans-serif'
        ctx.fillText(String(value),x(index),y(value) - 7)
        this.locations.push({x:x(index),point:points[index]})
      })
    },
    drawRadar() {
      const {ctx,width,height} = this
      const data = this.data.points
      if (data.length < 3) return
      const radius = Math.min(width / 2 - 40, height / 2 - 21)
      const coord = (index,value) => {
        const angle = index * Math.PI * 2 / data.length - Math.PI / 2
        return [width / 2 + Math.cos(angle) * radius * value, height / 2 + Math.sin(angle) * radius * value]
      }
      const path = (values,stroke,fill,dash = []) => {
        const complete = values.every(Number.isFinite)
        ctx.beginPath()
        let open = false
        values.forEach((value,index) => {
          if (!Number.isFinite(value)) { open = false; return }
          const position = coord(index,value)
          if (open) ctx.lineTo(...position)
          else ctx.moveTo(...position)
          open = true
        })
        if (complete) ctx.closePath()
        if (fill && complete) { ctx.fillStyle = fill; ctx.fill() }
        ctx.setLineDash(dash)
        ctx.strokeStyle = stroke; ctx.stroke()
        ctx.setLineDash([])
      }
      ctx.lineWidth = 1
      for (const ratio of [.25,.5,.75,1]) path(data.map(() => ratio),colors.line)
      data.forEach(({name},index) => {
        ctx.strokeStyle = colors.line
        ctx.beginPath(); ctx.moveTo(width / 2,height / 2); ctx.lineTo(...coord(index,1)); ctx.stroke()
        const [x,y] = coord(index,1.2)
        ctx.fillStyle = colors.ink; ctx.font = '12px sans-serif'; ctx.textAlign = 'center'; ctx.fillText(name,x,y + 4)
      })
      if (data.filter(row => row.prior !== null).length >= 3) path(data.map(row => row.prior),colors.blue,null,[4,3])
      path(data.map(row => row.current),colors.green,'rgba(75,157,126,.25)')
    }
  }
})
