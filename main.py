from flask import Flask, render_template

from data import db_session
from data.jobs import Jobs

app = Flask(__name__)
app.config["SECRET_KEY"] = "yandexlyceum_secret_key"


@app.route("/")
@app.route("/index")
def index():
    db_session.global_init("db/mars_explorer.db")
    db_sess = db_session.create_session()
    jobs = db_sess.query(Jobs).order_by(Jobs.id).all()
    return render_template("works_log.html", title="Works log", jobs=jobs)


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000)
