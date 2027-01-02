// fetch('/api/old') 는 더 쓰지 않는다
export const loadWeather = (city) => fetch('https://api.weather.example/v1/now?city=' + city)
