# 🤝 Contributing to Octopus AI

Thank you for your interest in contributing to **Octopus AI**! 🐙

We welcome contributions of all kinds — bug reports, feature requests, documentation improvements, and code contributions.

---

## 📋 Table of Contents

- [Code of Conduct](#-code-of-conduct)
- [Getting Started](#-getting-started)
- [Development Setup](#-development-setup)
- [How to Contribute](#-how-to-contribute)
- [Pull Request Process](#-pull-request-process)
- [Coding Standards](#-coding-standards)
- [Adding a New Tentacle (Tool)](#-adding-a-new-tentacle-tool)

---

## 📜 Code of Conduct

Be respectful, inclusive, and constructive. We follow the [Contributor Covenant](https://www.contributor-covenant.org/) code of conduct.

---

## 🚀 Getting Started

1. **Fork** the repository on [GitHub](https://github.com/Masriyan/Octopus-Ai)
2. **Clone** your fork locally:
   ```bash
   git clone https://github.com/Masriyan/Octopus-Ai.git
   cd Octopus-Ai
   ```
3. **Create a branch** for your changes:
   ```bash
   git checkout -b feature/your-feature-name
   ```

---

## 🔧 Development Setup

```bash
# Create virtual environment
python3 -m venv venv
source venv/bin/activate

# Install dependencies
pip install -r backend/requirements.txt

# Copy environment config
cp .env.example .env

# Start the backend (it also serves the UI)
./start.sh
```

Open the link `start.sh` prints (`http://127.0.0.1:8000/#token=…`). API calls from
scripts need the `X-Octopus-Token` header with the contents of `data/.session_token`.

### Running the tests

```bash
cd backend
../venv/bin/python -m pytest -q                       # offline backend suite
node --test tests/frontend_regressions.cjs            # frontend logic (Node ≥ 18)
../venv/bin/python tests/frontend_browser.py          # real Chrome smoke test
```

The suite never touches your real `data/` directory (it fails if a test does) and
needs no API keys. Network tests are opt-in and skipped by default.

---

## 💡 How to Contribute

### 🐛 Bug Reports

Open an [issue](https://github.com/Masriyan/Octopus-Ai/issues) with:

- A clear and descriptive title
- Steps to reproduce the bug
- Expected vs. actual behavior
- Your environment (OS, Python version, browser)

### ✨ Feature Requests

Open an [issue](https://github.com/Masriyan/Octopus-Ai/issues) with:

- A clear description of the feature
- Why it would be useful
- Any implementation ideas you have

### 📝 Documentation

Documentation improvements are always welcome! Fix typos, clarify instructions, add examples.

### 🔧 Code Contributions

1. Check existing [issues](https://github.com/Masriyan/Octopus-Ai/issues) for something to work on
2. Comment on the issue to let others know you're working on it
3. Follow the coding standards below
4. Submit a pull request

---

## 🔀 Pull Request Process

1. **Update documentation** if your changes affect the public API or usage
2. **Test your changes** locally — run the test commands above and add a regression test for every bug fix
3. **Never commit secrets or runtime data** — `.env`, `data/` (config, conversations, logs, token) and `__pycache__/` are git-ignored; keep it that way
4. **Write a clear PR description** explaining what and why
5. **Reference related issues** using `Fixes #123` or `Closes #123`
6. **Wait for review** — a maintainer will review and provide feedback

---

## 📐 Coding Standards

### Python (Backend)

- Follow **PEP 8** style guidelines
- Use **type hints** for function signatures
- Write **docstrings** for classes and public functions
- Keep functions focused and under 50 lines when possible
- Use `async/await` for all I/O operations

### JavaScript (Frontend)

- Use **vanilla JS** (no frameworks, no build step)
- Render model/tool/server data with `textContent` or sanitized Markdown — never raw `innerHTML`
- Call the API through `apiFetch()` so the session token is attached
- Keep functions small and descriptive
- Use `const`/`let` — never `var`
- Comment non-obvious logic

### General

- Commit messages should be clear and descriptive
- One logical change per commit
- Keep PRs focused — don't mix unrelated changes

---

## 🦑 Adding a New Tentacle (Tool)

Tools are **class-based** — subclass `BaseTool` and implement `async def execute`.
(See `backend/tools/plan_tool.py` and `delegate_tool.py` for real examples.)

1. Create `backend/tools/your_tool.py`:

   ```python
   from tools import BaseTool

   class YourTool(BaseTool):
       name = "your_tool_name"        # unique; first token is the default permission key
       category = "your_category"     # optional: groups it under a tools_enabled toggle
       description = "What this tool does (the model reads this to decide when to call it)."
       parameters = {
           "type": "object",
           "properties": {
               "param1": {"type": "string", "description": "Description"},
               "param2": {"type": "integer", "description": "Description"},
           },
           "required": ["param1"],
       }

       def risk(self, arguments: dict) -> str:
           # "read" | "reversible" | "sensitive" | "destructive" — sensitive and
           # destructive calls wait for the user's approval (approval_policy)
           return "read"

       async def execute(self, param1: str, param2: int = 10, **kwargs) -> dict:
           try:
               result = do_something(param1, param2)
               return {"status": "success", "output": result}
           except Exception as e:
               return {"status": "error", "error": str(e)}
   ```

2. Register it in `backend/tools/__init__.py` — import the class inside
   `register_all_tools()`, add it to the registration list, and add a new
   category to `TOOL_CATEGORIES`.

3. Add a permission default in `config.py` (`tools_enabled`) and a toggle in
   `frontend/index.html` under **Tentacle Permissions** with id `tool-<category>`.

4. Add an icon to the `TOOL_ICONS` map in `frontend/js/app.js`.

5. If it runs subprocesses, use the helpers in `tools/_proc.py`
   (`sandbox_argv`, `with_group_limits`, `safe_env`) instead of plain `subprocess`.

Arguments are validated against `parameters` before `execute` runs, and every
call is written to the audit log by the registry — tools don't need to do either.

---

## 🙏 Thank You!

Every contribution, no matter how small, makes Octopus AI better. Thank you for being part of this project! 🐙

---

<p align="center">
  <a href="https://github.com/Masriyan/Octopus-Ai">Back to Octopus AI</a>
</p>
