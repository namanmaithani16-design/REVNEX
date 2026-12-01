import { describe, expect, it } from 'vitest'

// The backend source of truth, read as text (Vite `?raw`): the drift checks below.
import backendModels from '../../../backend/app/modules/signals/models.py?raw'
import { LEVELS, RULE_LABEL, SIGNAL_TYPE_OPTIONS, SIGNAL_TYPES, SOURCE_LABEL } from './signalLabels'

/** The string values of a `class Name(StrEnum):` block of models.py. */
function enumValues(source: string, name: string): string[] {
  const block = new RegExp(`class ${name}\\(StrEnum\\):([\\s\\S]*?)(?=\\n\\S)`).exec(source)
  if (!block?.[1]) throw new Error(`${name} not found in backend signals/models.py`)
  return [...block[1].matchAll(/^\s+[A-Z_]+ = "([a-z_]+)"/gm)].map((m) => m[1] ?? '')
}

/** The names of models.py::DERIVED_TYPES (the signals-v1 rules). */
function derivedTypes(source: string): string[] {
  const tuple = /DERIVED_TYPES = \(([^)]*)\)/.exec(source)
  if (!tuple?.[1]) throw new Error('DERIVED_TYPES not found in backend signals/models.py')
  return [...tuple[1].matchAll(/"([a-z_]+)"/g)].map((m) => m[1] ?? '')
}

describe('signal labels match the backend (drift check)', () => {
  it('manual types = SignalType', () => {
    const backend = enumValues(backendModels, 'SignalType')
    expect(backend.length).toBeGreaterThan(0)
    expect(SIGNAL_TYPES.map((option) => option.value)).toEqual(backend)
  })

  it('automatic rule labels = DERIVED_TYPES', () => {
    const backend = derivedTypes(backendModels)
    expect(backend.length).toBeGreaterThan(0)
    expect(Object.keys(RULE_LABEL)).toEqual(backend)
  })

  it('levels and sources = SignalLevel / SignalSource', () => {
    expect(LEVELS.map((option) => option.value)).toEqual(enumValues(backendModels, 'SignalLevel'))
    expect(Object.keys(SOURCE_LABEL).sort()).toEqual(enumValues(backendModels, 'SignalSource').sort())
  })

  it('offers every type the API accepts, each once, automatic ones marked', () => {
    const values = SIGNAL_TYPE_OPTIONS.map((option) => option.value)
    expect(new Set(values).size).toBe(values.length)
    expect(values).toEqual([...enumValues(backendModels, 'SignalType'), ...derivedTypes(backendModels)])
    expect(SIGNAL_TYPE_OPTIONS.find((option) => option.value === 'meeting_momentum')?.label).toBe(
      'Meeting momentum (automatic)',
    )
  })
})
