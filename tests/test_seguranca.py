"""Testes de segurança. A base de dados é simulada: python -m pytest"""
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace as Obj

import pytest

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))
os.environ["SECRET_KEY"] = "x" * 64

import app as app_module
from persistence import users

EU, LIGA, EQUIPA, OUTRA = "U1", "L1", "E1", "E2"


@pytest.fixture
def client(monkeypatch):
    app_module.app.config.update(TESTING=True, WTF_CSRF_ENABLED=True)
    app_module.limiter.reset()
    liga = Obj(id=LIGA, nome="Liga", data_inicio="", data_fim="", id_tipo_liga="LT02", codigo_convite="SEGREDO")
    monkeypatch.setattr(app_module, "obter_liga_por_id", lambda i: liga)
    monkeypatch.setattr(app_module, "obter_participantes_liga",
                        lambda i: [{"nome": "Eu", "equipa": "A", "id_equipa": EQUIPA}])
    monkeypatch.setattr(app_module, "obter_todas_jornadas", lambda: [])
    monkeypatch.setattr(app_module, "obter_ranking_liga", lambda *a: [])
    monkeypatch.setattr(app_module, "login_user", lambda *a: None)
    with app_module.app.test_client() as c:
        with c.session_transaction() as s:
            s["user_id"] = EU
        yield c


def token(client):
    return re.search(r'name="csrf_token" value="([^"]+)"', client.get("/").text)[1]


# --- Passwords ---

class FakeDB:
    def __init__(self, guardada):
        self.row = Obj(ID=EU, PrimeiroNome="A", Apelido="B", Email="a@example.com", Senha=guardada)
        self.commits = 0

    def cursor(self): return self
    def fetchone(self): return self.row
    def commit(self): self.commits += 1
    def execute(self, sql, *params):
        if sql.startswith("UPDATE"):
            self.row.Senha = params[0][0]


def test_password_antiga_passa_a_hash(monkeypatch):
    db = FakeDB("antiga")
    monkeypatch.setattr(users, "create_connection", lambda: db)
    assert users.login_user("a@example.com", "errada") is None
    assert db.row.Senha == "antiga"
    assert users.login_user("a@example.com", "antiga")["id"] == EU
    assert db.row.Senha.startswith("$argon2id$") and len(db.row.Senha) <= 100
    assert db.commits == 1
    assert users.login_user("a@example.com", "antiga")["id"] == EU
    assert db.commits == 1
    assert users.login_user("a@example.com", "errada") is None
    assert users.login_user("a@example.com", db.row.Senha) is None  # o hash não serve de password


def test_registo_guarda_hash(monkeypatch):
    recebido = []

    class DB:
        def cursor(self): return self
        def execute(self, sql, *params): recebido.extend(params)
        def fetchone(self): return (EU, True, "ok")
        def commit(self): pass
        def close(self): pass

    monkeypatch.setattr(users, "create_connection", DB)
    assert users.create_user("A", "B", "a@example.com", "minha-password", "PT", "PT", "2000-01-01") == EU
    assert "minha-password" not in recebido
    assert recebido[3].startswith("$argon2id$")


# --- Pedidos ---

@pytest.mark.parametrize("url", ["/equipa/adicionar/gr/J1", "/equipa/remover/J1"])
def test_alteracoes_so_por_post_com_token(client, monkeypatch, url):
    feitas = []
    monkeypatch.setattr(app_module, "obter_equipa_por_utilizador", lambda u: Obj(id=EQUIPA))
    monkeypatch.setattr(app_module, "verificar_limites_equipa", lambda e: {"pode_adicionar_gr": True})
    for nome in ("adicionar_jogador_equipa", "remover_jogador_equipa"):
        monkeypatch.setattr(app_module, nome, lambda *a: feitas.append(a))
    assert client.get(url).status_code == 405
    assert client.post(url).status_code == 400
    assert feitas == []
    assert client.post(url, data={"csrf_token": token(client)}).status_code == 302
    assert feitas == [(EQUIPA, "J1")]


def test_login_tem_limite(client):
    dados = {"csrf_token": token(client), "email": "a@example.com", "password": "x"}
    codigos = [client.post("/login", data=dados).status_code for _ in range(11)]
    assert codigos == [200] * 10 + [429]


def test_todos_os_formularios_post_tem_token():
    for pagina in (RAIZ / "templates").glob("*.html"):
        html = pagina.read_text(encoding="utf-8")
        for form in re.findall(r'<form[^>]*method="POST"[^>]*>.*?</form>', html, re.S):
            assert "csrf_token()" in form, pagina.name
        assert not re.search(r'href="/equipa/(adicionar|remover)', html), pagina.name


# --- Ligas ---

def test_liga_privada_so_para_participantes(client, monkeypatch):
    monkeypatch.setattr(app_module, "verificar_participacao_liga", lambda *a: False)
    r = client.get(f"/liga/{LIGA}")
    assert r.status_code == 403 and "SEGREDO" not in r.text
    monkeypatch.setattr(app_module, "verificar_participacao_liga", lambda *a: True)
    r = client.get(f"/liga/{LIGA}")
    assert r.status_code == 200 and "SEGREDO" in r.text


def test_equipa_de_fora_da_liga(client, monkeypatch):
    vistas = []
    monkeypatch.setattr(app_module, "verificar_participacao_liga", lambda *a: True)
    monkeypatch.setattr(app_module, "obter_detalhes_equipa_para_visualizacao", lambda e: vistas.append(e) or {})
    monkeypatch.setattr(app_module, "obter_equipa_por_utilizador", lambda u: None)
    monkeypatch.setattr(app_module, "obter_jornada_atual", lambda: None)
    monkeypatch.setattr(app_module, "render_template", lambda *a, **k: "ok")
    assert client.get(f"/liga/{LIGA}/equipa/{OUTRA}").status_code == 403
    assert vistas == []
    assert client.get(f"/liga/{LIGA}/equipa/{EQUIPA}").status_code == 200


def test_erro_nao_mostra_detalhes(client, monkeypatch):
    def falha(*a):
        raise RuntimeError("detalhe interno")
    monkeypatch.setattr(app_module, "verificar_participacao_liga", falha)
    r = client.get(f"/liga/{LIGA}/equipa/{EQUIPA}")
    assert r.status_code == 500
    assert "Erro ao carregar equipa" in r.text and "detalhe interno" not in r.text


def test_codigo_sem_login(client):
    t = token(client)
    with client.session_transaction() as s:
        del s["user_id"]
    assert client.post("/juntar-liga-codigo", data={"csrf_token": t, "codigo": "X"}).status_code == 302


# --- Configuração ---

def test_sem_chave_nao_arranca(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SECRET_KEY")
    with pytest.raises(RuntimeError):
        app_module.obter_secret_key()
    (tmp_path / "conf.ini").write_text("[app]\nsecret_key = " + "k" * 64)
    assert app_module.obter_secret_key() == "k" * 64


@pytest.mark.parametrize("ficheiro", ["conf.ini", ".env", "persistence/__pycache__/x.pyc"])
def test_gitignore_funciona(ficheiro):
    r = subprocess.run(["git", "check-ignore", "-q", "--no-index", ficheiro], cwd=RAIZ)
    assert r.returncode == 0
