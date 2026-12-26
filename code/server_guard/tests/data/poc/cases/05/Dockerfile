FROM eclipse-temurin:21-jdk
WORKDIR /srv
COPY . .
RUN ./gradlew bootJar
EXPOSE 8081
CMD ["java", "-jar", "build/libs/app.jar"]
