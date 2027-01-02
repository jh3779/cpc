export async function loadOrders(userId: string) {
  return fetch(`/api/users/${userId}/orders`, {
    method: 'GET',
  })
}
