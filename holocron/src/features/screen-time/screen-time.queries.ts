import { queryOptions } from '@tanstack/react-query'
import {
  getScreenStatus,
  getScreenReport,
  getScreenDigest,
  getScreenSchedule,
  getHomeworkStatus,
  getScreenGuests,
  getScreenCredits,
} from './screen-time.api'

export const screenStatusQuery = queryOptions({
  queryKey: ['screen-time', 'status'],
  queryFn: () => getScreenStatus(),
  refetchInterval: 10_000,
})

export const screenReportQuery = queryOptions({
  queryKey: ['screen-time', 'report'],
  queryFn: () => getScreenReport(),
  staleTime: 60_000,
  refetchInterval: 60_000,
})

export const screenDigestQuery = queryOptions({
  queryKey: ['screen-time', 'digest'],
  queryFn: () => getScreenDigest(),
  staleTime: 60_000,
  refetchInterval: 60_000,
})

export const screenScheduleQuery = queryOptions({
  queryKey: ['screen-time', 'schedule'],
  queryFn: () => getScreenSchedule(),
  staleTime: 120_000,
  refetchInterval: 120_000,
})

export const homeworkStatusQuery = queryOptions({
  queryKey: ['screen-time', 'homework'],
  queryFn: () => getHomeworkStatus(),
  refetchInterval: 10_000,
})

export const screenGuestsQuery = queryOptions({
  queryKey: ['screen-time', 'guests'],
  queryFn: () => getScreenGuests(),
  staleTime: 60_000,
  refetchInterval: 60_000,
})

export const screenCreditsQuery = queryOptions({
  queryKey: ['screen-time', 'credits'],
  queryFn: () => getScreenCredits(),
  staleTime: 30_000,
  refetchInterval: 30_000,
})
