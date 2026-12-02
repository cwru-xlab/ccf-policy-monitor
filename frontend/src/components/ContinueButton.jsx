import { useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import './ContinueButton.css'

function ContinueButton({ watchKey, to, label }) {
  const navigate = useNavigate()
  const seenKey = `continueSeen:${watchKey}`

  const [seenAtVisitStart] = useState(() => localStorage.getItem(seenKey))

  const current = localStorage.getItem(watchKey)
  const currentRef = useRef(current)
  currentRef.current = current

  useEffect(() => {
    return () => {
      const latest = currentRef.current
      if (latest === null) {
        localStorage.removeItem(seenKey)
      } else {
        localStorage.setItem(seenKey, latest)
      }
    }
  }, [seenKey])

  if (current === seenAtVisitStart) return null

  return (
    <div className="ccf-continue-strip">
      <p className="ccf-continue-strip-text">
        Next step: <strong>{label}</strong>
      </p>
      <button
        type="button"
        className="ccf-continue-button"
        onClick={() => navigate(to)}
      >
        Continue →
      </button>
    </div>
  )
}

export default ContinueButton
