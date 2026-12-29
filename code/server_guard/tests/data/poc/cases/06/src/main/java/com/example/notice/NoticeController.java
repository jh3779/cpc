package com.example.notice;

import java.util.List;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RestController;

@RestController
public class NoticeController {
    @GetMapping("/health")
    public String health() {
        return "ok";
    }

    @GetMapping("/notices")
    public List<String> notices() {
        return List.of("open", "closed");
    }
}
