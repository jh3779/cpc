FROM eclipse-temurin:21-jdk
WORKDIR /srv
COPY . .
RUN ./gradlew bootJar
EXPOSE 8090
ENTRYPOINT ["java", "-jar", "build/libs/notice.jar"]
CMD ["--spring.main.banner-mode=off"]
