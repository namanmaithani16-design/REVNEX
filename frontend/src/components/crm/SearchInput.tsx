import { Search } from 'lucide-react'
import { useEffect, useId, useState } from 'react'

/** Search box that reports its value 300 ms after the user stops typing. */
export function SearchInput({
  label,
  value,
  onSearch,
}: {
  label: string
  value: string
  onSearch: (value: string) => void
}) {
  const id = useId()
  const [draft, setDraft] = useState(value)

  useEffect(() => {
    if (draft === value) return
    const timer = window.setTimeout(() => {
      onSearch(draft.trim())
    }, 300)
    return () => {
      window.clearTimeout(timer)
    }
  }, [draft, value, onSearch])

  return (
    <div className="relative min-w-[14rem] flex-1">
      <label htmlFor={id} className="sr-only">
        {label}
      </label>
      <Search
        aria-hidden="true"
        className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-slate-500"
      />
      <input
        id={id}
        type="search"
        value={draft}
        placeholder={label}
        onChange={(event) => {
          setDraft(event.target.value)
        }}
        className="w-full rounded-lg border border-navy-600 bg-navy-950/60 py-2 pr-3 pl-9 text-sm text-slate-100 placeholder:text-slate-500 focus:border-blue-400 focus:outline-none"
      />
    </div>
  )
}
