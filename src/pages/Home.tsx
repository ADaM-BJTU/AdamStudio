import '../styles/showcase.css'
import '../styles/publication.css'
import { RealStudio } from '../components/home/RealStudio'
import { Hero } from '../components/home/Hero'
import { ArchitectureDiagram } from '../components/home/ArchitectureDiagram'
import { LogoMarquee } from '../components/home/LogosStats'
import { News } from '../components/home/News'
import { QuickStart, ReportTeaser } from '../components/home/Sections'

export default function Home() {
  return (
    <>
      <Hero />
      <RealStudio />
      <ArchitectureDiagram />
      <LogoMarquee />
      <ReportTeaser />
      <News />
      <QuickStart />
    </>
  )
}
