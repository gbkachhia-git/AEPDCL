/** Handle (port) layout per element type — mirrors engines/sld/schema.py PORTS (the validation rules themselves come from /sld/rules). */
import { Position } from '@xyflow/react';
import type { SldType } from './types';

export type Side = 'top' | 'bottom' | 'left' | 'right';

export const PORT_SIDES: Record<SldType, Record<string, Side>> = {
  grid_source: { out: 'bottom' },
  busbar: { top: 'top', bottom: 'bottom' },
  power_transformer: { hv: 'top', lv: 'bottom' },
  distribution_transformer: { hv: 'top', lv: 'bottom' },
  circuit_breaker: { a: 'top', b: 'bottom' },
  isolator: { a: 'top', b: 'bottom' },
  switch: { a: 'top', b: 'bottom' },
  feeder: { in: 'top', out: 'bottom' },
  capacitor_bank: { conn: 'top' },
  generator: { conn: 'top' },
  solar_pv: { conn: 'top' },
  battery: { conn: 'top' },
  load: { conn: 'top' },
  meter: { conn: 'top' },
};

const ORDER: Side[] = ['top', 'right', 'bottom', 'left'];

/** Side of a port after the element is rotated by `deg` (clockwise); handle sides snap to the nearest 90 degrees. */
export function rotatedSide(side: Side, deg: number): Side {
  const steps = (((Math.round((deg || 0) / 90) % 4) + 4) % 4);
  return ORDER[(ORDER.indexOf(side) + steps) % 4];
}

export const toPosition = (s: Side): Position => ({ top: Position.Top, bottom: Position.Bottom, left: Position.Left, right: Position.Right })[s];
