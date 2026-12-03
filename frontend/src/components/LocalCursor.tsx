import { useEffect, useRef } from 'react'

// 系统光标在窗口内被全局隐藏(防屏幕共享暴露指针), 这里自绘一个圆点,
// 让用户本地仍能看到指针位置; 窗口有防截屏保护, 该圆点不会被对方看到。
export default function LocalCursor() {
  const dotRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    const dot = dotRef.current
    if (!dot) return
    let raf = 0
    let x = -100
    let y = -100
    let visible = false

    const apply = () => {
      dot.style.transform = `translate3d(${x}px, ${y}px, 0)`
      dot.style.opacity = visible ? '1' : '0'
    }

    const onMove = (event: MouseEvent) => {
      x = event.clientX
      y = event.clientY
      visible = true
      if (!raf) {
        raf = requestAnimationFrame(() => {
          raf = 0
          apply()
        })
      }
    }

    const onLeave = () => {
      visible = false
      if (raf) {
        cancelAnimationFrame(raf)
        raf = 0
      }
      apply()
    }

    document.addEventListener('mousemove', onMove)
    document.addEventListener('mouseleave', onLeave, true)
    return () => {
      document.removeEventListener('mousemove', onMove)
      document.removeEventListener('mouseleave', onLeave, true)
      if (raf) cancelAnimationFrame(raf)
    }
  }, [])

  return <div ref={dotRef} className="local-cursor" aria-hidden="true" />
}
