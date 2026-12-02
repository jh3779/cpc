from flask import Flask
app = Flask(__name__)
@app.get("/")
def home():
    with open("uploads/report.txt", "w") as f:
        f.write("ready")
    return "ok"
if __name__ == "__main__":
    app.run(port=5000)
