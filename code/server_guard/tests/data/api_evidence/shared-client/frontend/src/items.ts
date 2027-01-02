import { api } from './client'

export const loadItems = () => api.get('/items')
