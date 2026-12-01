// Time and day conversions shared by the calendar, the builder and Flow's cards.
import { describe, expect, it } from 'vitest'
import { daysLabel, displayToHHMM, hhmmToDisplay, hhmmToHours, hoursToHHMM, isOnlineOrTba, meetings, scheduleText, todayKey } from './adapters'

describe('times', () => {
  it.each([['00:05', '12:05 AM'], ['09:00', '9:00 AM'], ['12:00', '12:00 PM'], ['14:10', '2:10 PM'], ['23:59', '11:59 PM']])(
    '%s <-> %s', (hhmm, display) => {
      expect(hhmmToDisplay(hhmm)).toBe(display)
      expect(displayToHHMM(display)).toBe(hhmm)
    })

  it('converts to and from decimal hours', () => {
    expect(hhmmToHours('14:30')).toBe(14.5)
    expect(hoursToHHMM(9.75)).toBe('09:45')
  })
})

describe('days and sections', () => {
  it('labels day letters, R = Thursday', () => {
    expect(daysLabel('MWF')).toBe('Mon/Wed/Fri')
    expect(daysLabel('TR')).toBe('Tue/Thu')
    expect(daysLabel(null)).toBe('')
  })

  it('treats a section without days or times as online/TBA', () => {
    expect(isOnlineOrTba({ days: null, start_time: null, end_time: null })).toBe(true)
    expect(isOnlineOrTba({ days: 'MW', start_time: null, end_time: null })).toBe(true)
    expect(scheduleText({ days: null, start_time: null, end_time: null })).toBe('Online / TBA')
    expect(meetings({ days: 'MW', start_time: null, end_time: null })).toEqual([])
  })

  it('places weekday meetings on the timetable and skips weekends', () => {
    expect(meetings({ days: 'MWS', start_time: '14:10', end_time: '15:30' }).map(m => m.day)).toEqual([0, 2])
    expect(scheduleText({ days: 'MW', start_time: '14:10', end_time: '15:30' })).toBe('Mon/Wed · 2:10–3:30 PM')
    expect(scheduleText({ days: 'TR', start_time: '11:00', end_time: '12:20' })).toBe('Tue/Thu · 11:00 AM–12:20 PM')
  })

  it('knows today, and nothing on weekends', () => {
    expect(todayKey(new Date(2026, 10, 30))).toBe('Mon') // Nov 30, 2026 is a Monday
    expect(todayKey(new Date(2026, 11, 5))).toBeNull() // a Saturday
  })
})
