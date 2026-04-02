from flask import Flask, render_template

from forms.user import RegisterForm

app = Flask(__name__)
app.config["SECRET_KEY"] = "yandexlyceum_secret_key"


@app.route("/register", methods=["GET", "POST"])
def register():
    form = RegisterForm()
    message = ""
    if form.validate_on_submit() and form.password.data != form.password_again.data:
        message = "Пароли не совпадают"
    return render_template("register.html", title="Регистрация", form=form, message=message)


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000)
