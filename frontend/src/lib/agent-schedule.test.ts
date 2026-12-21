import { describe, expect, it } from 'vitest'
import { configToCron, parseCronToConfig } from './agent-schedule'

describe('agent schedule cron conversion', () => {
  it('saves the hourly interval as a cron the scheduler accepts', () => {
    expect(configToCron({ type: 'interval', interval: 60 })).toBe('0 * * * *')
  })

  it('keeps sub-hour intervals as step expressions', () => {
    expect(configToCron({ type: 'interval', interval: 5 })).toBe('*/5 * * * *')
    expect(configToCron({ type: 'interval', interval: 30 })).toBe('*/30 * * * *')
    expect(configToCron({ type: 'interval' })).toBe('*/30 * * * *')
  })

  it('reopens an hourly schedule as the hourly interval', () => {
    expect(parseCronToConfig('0 * * * *')).toEqual({ type: 'interval', interval: 60 })
    expect(parseCronToConfig(configToCron({ type: 'interval', interval: 60 }))).toEqual({
      type: 'interval',
      interval: 60,
    })
  })

  it('leaves other minute-0 crons as custom', () => {
    expect(parseCronToConfig('0 * * * 1-5')).toEqual({ type: 'cron', cron: '0 * * * 1-5' })
    expect(parseCronToConfig('0 */2 * * *')).toEqual({ type: 'cron', cron: '0 */2 * * *' })
  })

  it('round-trips daily, weekday and interval schedules', () => {
    expect(parseCronToConfig('30 15 * * *')).toEqual({ type: 'daily', time: '15:30' })
    expect(parseCronToConfig('0 9 * * 1-5')).toEqual({ type: 'weekdays', time: '09:00' })
    expect(parseCronToConfig('*/15 * * * *')).toEqual({ type: 'interval', interval: 15 })
  })
})
