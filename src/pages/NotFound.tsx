import { motion } from 'motion/react'
import { Button } from '../components/ui/Button'
import { Blobs } from '../components/ui/Blobs'

export default function NotFound() {
  return (
    <section className="relative isolate grid min-h-[80vh] place-items-center overflow-hidden px-6 pt-24 text-center">
      <Blobs dim />
      <div>
        <motion.div
          className="font-display text-[clamp(120px,22vw,260px)] font-extrabold leading-none tracking-tighter"
          animate={{ rotate: [-2, 2, -2] }}
          transition={{ duration: 4, repeat: Infinity, ease: 'easeInOut' }}
        >
          4<span className="text-brand">0</span>4
        </motion.div>
        <p className="mt-4 text-lg text-muted">这个环境分支还没被创建。</p>
        <div className="mt-8 flex justify-center">
          <Button to="/">回到首页</Button>
        </div>
      </div>
    </section>
  )
}
