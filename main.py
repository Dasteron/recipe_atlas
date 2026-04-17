import os
import re
import sqlite3
import uuid
from datetime import datetime
from functools import wraps
from pathlib import Path

import requests
from dotenv import load_dotenv
from flask import Flask, abort, flash, jsonify, redirect, render_template, request, session, url_for
from flask_login import LoginManager, UserMixin, current_user, login_required, login_user, logout_user
from flask_sqlalchemy import SQLAlchemy
from flask_wtf import FlaskForm
from sqlalchemy import func
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename
from wtforms import PasswordField, StringField, SubmitField, TextAreaField
from wtforms.validators import DataRequired, Email, EqualTo, Length

BASE_DIR = Path(__file__).resolve().parent
DB_DIR = BASE_DIR / 'db'
UPLOAD_DIR = BASE_DIR / 'static' / 'uploads'
DB_DIR.mkdir(parents=True, exist_ok=True)
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
load_dotenv()


def resolve_database_url(raw_url):
    default_url = f'sqlite:///{(DB_DIR / "recipes.db").as_posix()}'
    if not raw_url:
        return default_url
    if raw_url.startswith('sqlite:///') and not raw_url.startswith('sqlite:////'):
        path_with_query = raw_url[len('sqlite:///'):]
        path_only, sep, query = path_with_query.partition('?')
        if path_only == ':memory:':
            return raw_url
        absolute_path = (BASE_DIR / path_only).resolve()
        absolute_path.parent.mkdir(parents=True, exist_ok=True)
        normalized = f'sqlite:///{absolute_path.as_posix()}'
        if sep:
            normalized = f'{normalized}?{query}'
        return normalized
    return raw_url


app = Flask(__name__)
app.config['SECRET_KEY'] = os.getenv('SECRET_KEY', 'dev_secret_key_change_me')
app.config['SQLALCHEMY_DATABASE_URI'] = resolve_database_url(os.getenv('DATABASE_URL'))
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['MAX_CONTENT_LENGTH'] = 8 * 1024 * 1024

ALLOWED_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.gif', '.webp'}
YANDEX_SPELLER_URL = 'https://speller.yandex.net/services/spellservice.json/checkText'
ADMIN_PANEL_PASSWORD = os.getenv('ADMIN_PANEL_PASSWORD', 'change_admin_password')


db = SQLAlchemy(app)
login_manager = LoginManager(app)
login_manager.login_view = 'login'
login_manager.login_message = 'Сначала войдите в аккаунт.'


class User(UserMixin, db.Model):
    __tablename__ = 'users'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(120), unique=True, index=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    is_admin = db.Column(db.Boolean, default=False, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    recipes = db.relationship('Recipe', back_populates='author', cascade='all, delete-orphan')
    ratings = db.relationship('Rating', back_populates='user', cascade='all, delete-orphan')
    favorites = db.relationship('Favorite', back_populates='user', cascade='all, delete-orphan')

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)


class Recipe(db.Model):
    __tablename__ = 'recipes'

    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(150), nullable=False)
    description = db.Column(db.Text, nullable=False)
    ingredients = db.Column(db.Text, nullable=False)
    cook_time = db.Column(db.Integer, nullable=False)
    time_min = db.Column(db.Integer, nullable=True)
    time_max = db.Column(db.Integer, nullable=True)
    photo_filename = db.Column(db.String(255), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    author = db.relationship('User', back_populates='recipes')

    ratings = db.relationship('Rating', back_populates='recipe', cascade='all, delete-orphan')
    favorites = db.relationship('Favorite', back_populates='recipe', cascade='all, delete-orphan')

    @property
    def ratings_count(self):
        return len(self.ratings)

    @property
    def average_rating(self):
        if not self.ratings:
            return 0
        return round(sum(r.value for r in self.ratings) / len(self.ratings), 2)


class Rating(db.Model):
    __tablename__ = 'ratings'

    id = db.Column(db.Integer, primary_key=True)
    value = db.Column(db.Integer, nullable=False)

    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    recipe_id = db.Column(db.Integer, db.ForeignKey('recipes.id'), nullable=False)

    user = db.relationship('User', back_populates='ratings')
    recipe = db.relationship('Recipe', back_populates='ratings')

    __table_args__ = (db.UniqueConstraint('user_id', 'recipe_id', name='uq_user_recipe_rating'),)


class Favorite(db.Model):
    __tablename__ = 'favorites'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    recipe_id = db.Column(db.Integer, db.ForeignKey('recipes.id'), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    user = db.relationship('User', back_populates='favorites')
    recipe = db.relationship('Recipe', back_populates='favorites')

    __table_args__ = (db.UniqueConstraint('user_id', 'recipe_id', name='uq_user_recipe_favorite'),)


class RegisterForm(FlaskForm):
    name = StringField('Имя', validators=[DataRequired(), Length(min=2, max=100)])
    email = StringField('Email', validators=[DataRequired(), Email(), Length(max=120)])
    password = PasswordField('Пароль', validators=[DataRequired(), Length(min=6, max=128)])
    password_again = PasswordField('Повторите пароль', validators=[DataRequired(), EqualTo('password')])
    submit = SubmitField('Зарегистрироваться')


class LoginForm(FlaskForm):
    email = StringField('Email', validators=[DataRequired(), Email(), Length(max=120)])
    password = PasswordField('Пароль', validators=[DataRequired(), Length(min=6, max=128)])
    submit = SubmitField('Войти')


class AdminAccessForm(FlaskForm):
    password = PasswordField('Пароль администратора', validators=[DataRequired(), Length(min=4, max=128)])
    submit = SubmitField('Открыть админку')


class RecipeForm(FlaskForm):
    title = StringField('Название', validators=[DataRequired(), Length(min=2, max=150)])
    description = TextAreaField('Описание', validators=[DataRequired(), Length(min=5)])
    ingredients = TextAreaField('Ингредиенты', validators=[DataRequired(), Length(min=3)])
    cook_time = StringField('Время приготовления', validators=[DataRequired(), Length(min=1, max=30)])
    submit = SubmitField('Сохранить')


@login_manager.user_loader
def load_user(user_id):
    return db.session.get(User, int(user_id))


def admin_required(fn):
    @wraps(fn)
    @login_required
    def wrapper(*args, **kwargs):
        if not current_user.is_admin:
            abort(403)
        if not session.get('admin_unlocked'):
            return redirect(url_for('admin_unlock', next=request.path))
        return fn(*args, **kwargs)

    return wrapper


def is_allowed_file(filename):
    return Path(filename).suffix.lower() in ALLOWED_EXTENSIONS


def save_photo(file_storage):
    if not file_storage or not file_storage.filename:
        return None

    original = secure_filename(file_storage.filename)
    suffix = Path(original).suffix.lower()
    if suffix not in ALLOWED_EXTENSIONS:
        return None

    unique_name = f'{uuid.uuid4().hex}{suffix}'
    target = UPLOAD_DIR / unique_name
    file_storage.save(target)
    return unique_name


def delete_photo(filename):
    if not filename:
        return
    path = UPLOAD_DIR / filename
    if path.exists():
        path.unlink()


def parse_ingredients(raw_text):
    if not isinstance(raw_text, str):
        return []
    text = raw_text.replace('\r', '\n').replace(';', ',').replace('\n', ',')
    items = [item.strip(' \t-•') for item in text.split(',')]
    return [item for item in items if item]


def parse_cook_time_input(raw_value):
    if raw_value is None:
        raise ValueError('Не указано время приготовления')

    if isinstance(raw_value, int):
        if raw_value <= 0:
            raise ValueError('Время должно быть положительным')
        return raw_value, raw_value

    text = str(raw_value).strip().lower()
    text = text.replace('минут', '').replace('минута', '').replace('минуты', '').replace('мин', '')
    text = text.replace('–', '-').replace('—', '-')
    text = re.sub(r'\s+', '', text)

    if not text:
        raise ValueError('Не указано время приготовления')

    if '-' in text:
        left, right = text.split('-', 1)
        if not (left.isdigit() and right.isdigit()):
            raise ValueError('Некорректный диапазон времени')
        min_value = int(left)
        max_value = int(right)
        if min_value <= 0 or max_value <= 0:
            raise ValueError('Время должно быть положительным')
        if min_value > max_value:
            min_value, max_value = max_value, min_value
        return min_value, max_value

    if text.isdigit():
        value = int(text)
        if value <= 0:
            raise ValueError('Время должно быть положительным')
        return value, value

    raise ValueError('Используйте формат: 35 или 30-40')


def get_recipe_time_bounds(recipe):
    min_value = recipe.time_min if recipe.time_min is not None else recipe.cook_time
    max_value = recipe.time_max if recipe.time_max is not None else recipe.cook_time
    if min_value is None and max_value is None:
        return None, None
    if min_value is None:
        min_value = max_value
    if max_value is None:
        max_value = min_value
    if min_value > max_value:
        min_value, max_value = max_value, min_value
    return min_value, max_value


def format_cook_time(recipe):
    min_value, max_value = get_recipe_time_bounds(recipe)
    if min_value is None:
        return 'Время не указано'
    if min_value == max_value:
        return f'{min_value} мин'
    return f'{min_value}-{max_value} мин'


def format_cook_time_for_input(recipe):
    min_value, max_value = get_recipe_time_bounds(recipe)
    if min_value is None:
        return ''
    if min_value == max_value:
        return str(min_value)
    return f'{min_value}-{max_value}'


def recipe_to_dict(recipe):
    min_value, max_value = get_recipe_time_bounds(recipe)
    return {
        'id': recipe.id,
        'title': recipe.title,
        'description': recipe.description,
        'ingredients': recipe.ingredients,
        'cook_time': recipe.cook_time,
        'time_min': min_value,
        'time_max': max_value,
        'cook_time_text': format_cook_time(recipe),
        'created_at': recipe.created_at.isoformat(),
        'author': {'id': recipe.author.id, 'name': recipe.author.name},
        'photo_url': url_for('static', filename=f'uploads/{recipe.photo_filename}') if recipe.photo_filename else None,
        'average_rating': recipe.average_rating,
        'ratings_count': recipe.ratings_count,
    }


def get_favorite_recipe_ids(user_id):
    if not user_id:
        return set()
    rows = db.session.query(Favorite.recipe_id).filter(Favorite.user_id == user_id).all()
    return {row[0] for row in rows}


def ensure_schema_compatibility():
    uri = app.config['SQLALCHEMY_DATABASE_URI']
    if not uri.startswith('sqlite:///'):
        return

    db_path = uri[len('sqlite:///'):].split('?', 1)[0]
    if not db_path:
        return

    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()

    def has_table(name):
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?", (name,))
        return cursor.fetchone() is not None

    def add_column_if_missing(table, column_name, column_sql):
        cursor.execute(f'PRAGMA table_info({table})')
        columns = {row[1] for row in cursor.fetchall()}
        if column_name not in columns:
            cursor.execute(f'ALTER TABLE {table} ADD COLUMN {column_sql}')

    if has_table('users'):
        add_column_if_missing('users', 'is_admin', 'is_admin INTEGER NOT NULL DEFAULT 0')

    if has_table('recipes'):
        add_column_if_missing('recipes', 'time_min', 'time_min INTEGER')
        add_column_if_missing('recipes', 'time_max', 'time_max INTEGER')

    conn.commit()
    conn.close()


def ensure_admin_exists():
    if User.query.count() == 0:
        return
    if User.query.filter_by(is_admin=True).first():
        return
    first_user = User.query.order_by(User.id.asc()).first()
    if first_user:
        first_user.is_admin = True
        db.session.commit()


@app.context_processor
def inject_helpers():
    return {'cook_time_text': format_cook_time}


@app.route('/')
def index():
    q = request.args.get('q', '').strip()
    min_time_arg = request.args.get('min_time', '').strip()
    max_time_arg = request.args.get('max_time', '').strip()
    min_rating_arg = request.args.get('min_rating', '').strip()
    has_photo = request.args.get('has_photo') == '1'
    only_mine = request.args.get('only_mine') == '1'
    sort = request.args.get('sort', 'newest').strip()

    min_time = None
    max_time = None
    min_rating = None

    if min_time_arg.isdigit():
        min_time = int(min_time_arg)
    if max_time_arg.isdigit():
        max_time = int(max_time_arg)
    try:
        if min_rating_arg:
            min_rating = float(min_rating_arg)
    except ValueError:
        min_rating = None

    rating_subq = (
        db.session.query(Rating.recipe_id.label('recipe_id'), func.avg(Rating.value).label('avg_rating'))
        .group_by(Rating.recipe_id)
        .subquery()
    )

    time_min_expr = func.coalesce(Recipe.time_min, Recipe.cook_time)
    time_max_expr = func.coalesce(Recipe.time_max, Recipe.cook_time)

    recipes_query = Recipe.query.outerjoin(rating_subq, rating_subq.c.recipe_id == Recipe.id)

    if q:
        mask = f'%{q}%'
        recipes_query = recipes_query.filter(
            db.or_(
                Recipe.title.ilike(mask),
                Recipe.description.ilike(mask),
                Recipe.ingredients.ilike(mask),
                User.name.ilike(mask),
            )
        ).join(User, User.id == Recipe.user_id)

    if min_time is not None:
        recipes_query = recipes_query.filter(time_max_expr >= min_time)
    if max_time is not None:
        recipes_query = recipes_query.filter(time_min_expr <= max_time)
    if min_rating is not None:
        recipes_query = recipes_query.filter(func.coalesce(rating_subq.c.avg_rating, 0) >= min_rating)
    if has_photo:
        recipes_query = recipes_query.filter(Recipe.photo_filename.isnot(None)).filter(Recipe.photo_filename != '')
    if only_mine and current_user.is_authenticated:
        recipes_query = recipes_query.filter(Recipe.user_id == current_user.id)

    if sort == 'rating':
        recipes_query = recipes_query.order_by(func.coalesce(rating_subq.c.avg_rating, 0).desc(), Recipe.created_at.desc())
    elif sort == 'time_asc':
        recipes_query = recipes_query.order_by(time_min_expr.asc(), Recipe.created_at.desc())
    else:
        sort = 'newest'
        recipes_query = recipes_query.order_by(Recipe.created_at.desc())

    recipes = recipes_query.all()
    favorite_recipe_ids = get_favorite_recipe_ids(current_user.id) if current_user.is_authenticated else set()

    return render_template(
        'index.html',
        recipes=recipes,
        q=q,
        min_time=min_time_arg,
        max_time=max_time_arg,
        min_rating=min_rating_arg,
        has_photo=has_photo,
        only_mine=only_mine,
        sort=sort,
        favorite_recipe_ids=favorite_recipe_ids,
    )


@app.route('/register', methods=['GET', 'POST'])
def register():
    if current_user.is_authenticated:
        return redirect(url_for('index'))

    form = RegisterForm()
    if form.validate_on_submit():
        if User.query.filter_by(email=form.email.data.lower()).first():
            flash('Пользователь с таким email уже существует.', 'danger')
            return render_template('register.html', form=form)

        first_user = User.query.count() == 0
        user = User(name=form.name.data.strip(), email=form.email.data.strip().lower(), is_admin=first_user)
        user.set_password(form.password.data)
        db.session.add(user)
        db.session.commit()

        flash('Регистрация успешна. Теперь войдите.', 'success')
        return redirect(url_for('login'))
    return render_template('register.html', form=form)


@app.route('/login', methods=['GET', 'POST'])
def login():
    if current_user.is_authenticated:
        return redirect(url_for('index'))

    form = LoginForm()
    if form.validate_on_submit():
        user = User.query.filter_by(email=form.email.data.strip().lower()).first()
        if user and user.check_password(form.password.data):
            login_user(user)
            session.pop('admin_unlocked', None)
            flash('Вы вошли в аккаунт.', 'success')
            return redirect(url_for('index'))
        flash('Неверный email или пароль.', 'danger')
    return render_template('login.html', form=form)


@app.route('/logout')
@login_required
def logout():
    session.pop('admin_unlocked', None)
    logout_user()
    flash('Вы вышли из аккаунта.', 'info')
    return redirect(url_for('index'))


@app.route('/admin/auth', methods=['GET', 'POST'])
@login_required
def admin_unlock():
    if not current_user.is_admin:
        abort(403)

    if session.get('admin_unlocked'):
        return redirect(url_for('admin_dashboard'))

    form = AdminAccessForm()
    next_url = request.args.get('next', '').strip()
    if request.method == 'POST':
        next_url = request.form.get('next_url', next_url).strip()
    if form.validate_on_submit():
        if form.password.data == ADMIN_PANEL_PASSWORD:
            session['admin_unlocked'] = True
            flash('Доступ к админке открыт.', 'success')
            if next_url.startswith('/admin'):
                return redirect(next_url)
            return redirect(url_for('admin_dashboard'))
        flash('Неверный пароль администратора.', 'danger')

    return render_template('admin_unlock.html', form=form, next_url=next_url)


@app.route('/profile')
@login_required
def profile():
    recipes = Recipe.query.filter_by(user_id=current_user.id).order_by(Recipe.created_at.desc()).all()
    favorite_recipe_ids = get_favorite_recipe_ids(current_user.id)
    return render_template('profile.html', user=current_user, recipes=recipes, favorite_recipe_ids=favorite_recipe_ids)


@app.route('/favorites')
@login_required
def favorites():
    recipes = (
        Recipe.query.join(Favorite, Favorite.recipe_id == Recipe.id)
        .filter(Favorite.user_id == current_user.id)
        .order_by(Favorite.created_at.desc())
        .all()
    )
    favorite_recipe_ids = get_favorite_recipe_ids(current_user.id)
    return render_template('favorites.html', recipes=recipes, favorite_recipe_ids=favorite_recipe_ids)


@app.route('/recipe/new', methods=['GET', 'POST'])
@login_required
def recipe_new():
    form = RecipeForm()
    if form.validate_on_submit():
        try:
            time_min, time_max = parse_cook_time_input(form.cook_time.data)
        except ValueError as e:
            flash(str(e), 'danger')
            return render_template('recipe_form.html', form=form, page_title='Новый рецепт', submit_label='Создать')

        photo_filename = save_photo(request.files.get('photo'))
        recipe = Recipe(
            title=form.title.data.strip(),
            description=form.description.data.strip(),
            ingredients=form.ingredients.data.strip(),
            cook_time=time_min,
            time_min=time_min,
            time_max=time_max,
            photo_filename=photo_filename,
            user_id=current_user.id,
        )
        db.session.add(recipe)
        db.session.commit()
        flash('Рецепт добавлен.', 'success')
        return redirect(url_for('recipe_detail', recipe_id=recipe.id))
    return render_template('recipe_form.html', form=form, page_title='Новый рецепт', submit_label='Создать')


@app.route('/recipe/<int:recipe_id>')
def recipe_detail(recipe_id):
    recipe = Recipe.query.get_or_404(recipe_id)
    user_rating = None
    is_favorite = False
    ingredients_list = parse_ingredients(recipe.ingredients)

    if current_user.is_authenticated:
        user_rating = Rating.query.filter_by(user_id=current_user.id, recipe_id=recipe.id).first()
        is_favorite = Favorite.query.filter_by(user_id=current_user.id, recipe_id=recipe.id).first() is not None

    return render_template(
        'recipe_detail.html',
        recipe=recipe,
        user_rating=user_rating,
        is_favorite=is_favorite,
        ingredients_list=ingredients_list,
    )


@app.route('/recipe/<int:recipe_id>/favorite', methods=['POST'])
@login_required
def recipe_favorite_toggle(recipe_id):
    recipe = Recipe.query.get_or_404(recipe_id)
    favorite = Favorite.query.filter_by(user_id=current_user.id, recipe_id=recipe.id).first()
    if favorite:
        db.session.delete(favorite)
        flash('Рецепт убран из избранного.', 'info')
    else:
        db.session.add(Favorite(user_id=current_user.id, recipe_id=recipe.id))
        flash('Рецепт добавлен в избранное.', 'success')
    db.session.commit()

    next_url = request.form.get('next', '').strip()
    if next_url.startswith('/'):
        return redirect(next_url)
    return redirect(url_for('recipe_detail', recipe_id=recipe.id))


@app.route('/recipe/<int:recipe_id>/edit', methods=['GET', 'POST'])
@login_required
def recipe_edit(recipe_id):
    recipe = Recipe.query.get_or_404(recipe_id)
    if recipe.user_id != current_user.id and not current_user.is_admin:
        abort(403)

    form = RecipeForm(obj=recipe)
    if request.method == 'GET':
        form.cook_time.data = format_cook_time_for_input(recipe)

    if form.validate_on_submit():
        try:
            time_min, time_max = parse_cook_time_input(form.cook_time.data)
        except ValueError as e:
            flash(str(e), 'danger')
            return render_template(
                'recipe_form.html',
                form=form,
                page_title='Редактирование рецепта',
                submit_label='Сохранить',
                recipe=recipe,
            )

        recipe.title = form.title.data.strip()
        recipe.description = form.description.data.strip()
        recipe.ingredients = form.ingredients.data.strip()
        recipe.cook_time = time_min
        recipe.time_min = time_min
        recipe.time_max = time_max

        new_photo = request.files.get('photo')
        uploaded_filename = save_photo(new_photo)
        if uploaded_filename:
            delete_photo(recipe.photo_filename)
            recipe.photo_filename = uploaded_filename

        db.session.commit()
        flash('Рецепт обновлён.', 'success')
        return redirect(url_for('recipe_detail', recipe_id=recipe.id))

    return render_template(
        'recipe_form.html',
        form=form,
        page_title='Редактирование рецепта',
        submit_label='Сохранить',
        recipe=recipe,
    )


@app.route('/recipe/<int:recipe_id>/delete', methods=['POST'])
@login_required
def recipe_delete(recipe_id):
    recipe = Recipe.query.get_or_404(recipe_id)
    if recipe.user_id != current_user.id and not current_user.is_admin:
        abort(403)

    delete_photo(recipe.photo_filename)
    db.session.delete(recipe)
    db.session.commit()
    flash('Рецепт удалён.', 'info')
    return redirect(url_for('index'))


@app.route('/recipe/<int:recipe_id>/rate', methods=['POST'])
@login_required
def recipe_rate(recipe_id):
    recipe = Recipe.query.get_or_404(recipe_id)
    try:
        value = int(request.form.get('value', '0'))
    except ValueError:
        value = 0

    if value < 1 or value > 5:
        flash('Оценка должна быть от 1 до 5.', 'danger')
        return redirect(url_for('recipe_detail', recipe_id=recipe_id))

    rating = Rating.query.filter_by(user_id=current_user.id, recipe_id=recipe.id).first()
    if rating:
        rating.value = value
    else:
        db.session.add(Rating(user_id=current_user.id, recipe_id=recipe.id, value=value))
    db.session.commit()

    flash('Оценка сохранена.', 'success')
    return redirect(url_for('recipe_detail', recipe_id=recipe_id))


@app.route('/admin')
@admin_required
def admin_dashboard():
    users_count = User.query.count()
    recipes_count = Recipe.query.count()
    ratings_count = Rating.query.count()
    favorites_count = Favorite.query.count()
    recent_recipes = Recipe.query.order_by(Recipe.created_at.desc()).limit(8).all()
    return render_template(
        'admin_dashboard.html',
        users_count=users_count,
        recipes_count=recipes_count,
        ratings_count=ratings_count,
        favorites_count=favorites_count,
        recent_recipes=recent_recipes,
    )


@app.route('/admin/users')
@admin_required
def admin_users():
    users = User.query.order_by(User.created_at.desc()).all()
    return render_template('admin_users.html', users=users)


@app.route('/admin/users/<int:user_id>/toggle-admin', methods=['POST'])
@admin_required
def admin_toggle_admin(user_id):
    user = User.query.get_or_404(user_id)

    if user.id == current_user.id and user.is_admin:
        admins_count = User.query.filter_by(is_admin=True).count()
        if admins_count <= 1:
            flash('Нельзя снять права у последнего администратора.', 'danger')
            return redirect(url_for('admin_users'))

    user.is_admin = not user.is_admin
    db.session.commit()
    flash('Права администратора обновлены.', 'success')
    return redirect(url_for('admin_users'))


@app.route('/admin/recipes')
@admin_required
def admin_recipes():
    recipes = Recipe.query.order_by(Recipe.created_at.desc()).all()
    return render_template('admin_recipes.html', recipes=recipes)


@app.route('/admin/recipes/<int:recipe_id>/delete', methods=['POST'])
@admin_required
def admin_recipe_delete(recipe_id):
    recipe = Recipe.query.get_or_404(recipe_id)
    delete_photo(recipe.photo_filename)
    db.session.delete(recipe)
    db.session.commit()
    flash('Рецепт удалён администратором.', 'info')
    return redirect(url_for('admin_recipes'))


@app.route('/spellcheck', methods=['POST'])
def spellcheck():
    data = request.get_json(silent=True) or {}
    text = data.get('text', '')
    if not isinstance(text, str):
        return jsonify({'ok': False, 'message': 'Некорректный формат текста.'}), 400

    try:
        response = requests.get(
            YANDEX_SPELLER_URL,
            params={'text': text, 'lang': 'ru'},
            timeout=7,
        )
        response.raise_for_status()
        payload = response.json()
        errors = []
        for item in payload:
            errors.append(
                {
                    'word': item.get('word', ''),
                    'suggestions': item.get('s', []),
                    'position': item.get('pos', 0),
                    'length': item.get('len', 0),
                }
            )
        return jsonify({'ok': True, 'errors': errors})
    except requests.RequestException:
        return jsonify({'ok': False, 'message': 'Сервис проверки сейчас недоступен.'}), 503


@app.route('/api/recipes', methods=['GET'])
def api_recipes_list():
    recipes = Recipe.query.order_by(Recipe.created_at.desc()).all()
    return jsonify({'recipes': [recipe_to_dict(r) for r in recipes]})


@app.route('/api/recipes/<int:recipe_id>', methods=['GET'])
def api_recipe_one(recipe_id):
    recipe = Recipe.query.get_or_404(recipe_id)
    return jsonify({'recipe': recipe_to_dict(recipe)})


@app.route('/api/recipes', methods=['POST'])
def api_recipe_create():
    if not current_user.is_authenticated:
        return jsonify({'error': 'Unauthorized'}), 401

    data = request.get_json(silent=True) or {}
    required = ('title', 'description', 'ingredients', 'cook_time')
    if not all(key in data for key in required):
        return jsonify({'error': 'Missing required fields'}), 400

    try:
        time_min, time_max = parse_cook_time_input(data.get('cook_time'))
    except ValueError as e:
        return jsonify({'error': str(e)}), 400

    recipe = Recipe(
        title=str(data['title']).strip(),
        description=str(data['description']).strip(),
        ingredients=str(data['ingredients']).strip(),
        cook_time=time_min,
        time_min=time_min,
        time_max=time_max,
        user_id=current_user.id,
    )
    db.session.add(recipe)
    db.session.commit()
    return jsonify({'recipe': recipe_to_dict(recipe)}), 201


@app.route('/api/recipes/<int:recipe_id>', methods=['DELETE'])
def api_recipe_delete(recipe_id):
    if not current_user.is_authenticated:
        return jsonify({'error': 'Unauthorized'}), 401

    recipe = Recipe.query.get_or_404(recipe_id)
    if recipe.user_id != current_user.id and not current_user.is_admin:
        return jsonify({'error': 'Forbidden'}), 403

    delete_photo(recipe.photo_filename)
    db.session.delete(recipe)
    db.session.commit()
    return jsonify({'ok': True})


@app.errorhandler(403)
def forbidden(_):
    return render_template('error.html', title='Доступ запрещён', message='У вас нет прав для этого действия.'), 403


@app.errorhandler(404)
def not_found(_):
    return render_template('error.html', title='Не найдено', message='Страница не найдена.'), 404


@app.errorhandler(500)
def server_error(_):
    return render_template('error.html', title='Ошибка сервера', message='Что-то пошло не так. Попробуйте позже.'), 500


with app.app_context():
    db.create_all()
    ensure_schema_compatibility()
    ensure_admin_exists()


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=8080, debug=True)
