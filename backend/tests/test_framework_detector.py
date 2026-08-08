from app.services.framework_detector import detect_framework


def test_detects_django():
    source = "from django.db import models\n\nclass User(models.Model):\n    pass\n"
    assert detect_framework(source) == "django"


def test_detects_flask():
    source = "from flask import Flask\n\napp = Flask(__name__)\n"
    assert detect_framework(source) == "flask"


def test_detects_express():
    source = "const express = require('express');\nconst app = express();\n"
    assert detect_framework(source) == "express"


def test_detects_spring():
    source = "@RestController\npublic class UserController {\n}\n"
    assert detect_framework(source) == "spring"


def test_no_framework_detected_returns_none():
    assert detect_framework("def add(a, b):\n    return a + b\n") is None
