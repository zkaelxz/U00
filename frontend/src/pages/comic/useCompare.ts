/* State of the editor's before/after slider. */
import { useState } from 'react'

export type Compare = { on: boolean; at: number; setOn: (on: boolean) => void; setAt: (at: number) => void }

export function useCompare(): Compare {
  const [on, setOn] = useState(false)
  const [at, setAt] = useState(50)
  return { on, at, setOn, setAt }
}
