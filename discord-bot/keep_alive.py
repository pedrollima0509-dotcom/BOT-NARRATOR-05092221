from flask import Flask
from threading import Thread

app = Flask(__name__)

@app.route("/")
def home():
    return "Bot de Narração RP — Online ✅"

def keep_alive():
    t = Thread(target=lambda: app.run(host="0.0.0.0", port=3000), daemon=True)
    t.start()
