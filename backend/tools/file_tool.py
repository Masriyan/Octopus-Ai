"""
Octopus AI — File Tentacle 📁
Read, write, list, and search files.
"""
import os
import glob
import shutil
import tempfile
from pathlib import Path
from tools import BaseTool

_READ_OPS = {"read", "read_lines", "list", "search", "info"}


def _atomic_write(path: str, content: str) -> str | None:
    """Write via temp file + os.replace; keep one backup of an existing file.

    Returns the backup path when a previous version was preserved."""
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    backup = None
    if os.path.isfile(path):
        backup = path + ".octopus-bak"
        shutil.copy2(path, backup)
    fd, tmp = tempfile.mkstemp(prefix=".octopus-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
        # mkstemp creates 0600; keep the original file's mode (or a normal 0644).
        os.chmod(tmp, os.stat(backup).st_mode & 0o7777 if backup else 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return backup


class FileTool(BaseTool):
    name = "file_operations"
    description = "Perform file system operations: read files, write files, list directories, search for files by name or content. Use for viewing code, editing files, exploring project structure."
    parameters = {
        "type": "object",
        "properties": {
            "operation": {
                "type": "string",
                "enum": ["read", "read_lines", "write", "edit", "list", "search", "info", "mkdir", "delete"],
                "description": "The file operation to perform"
            },
            "path": {
                "type": "string",
                "description": "File or directory path"
            },
            "content": {
                "type": "string",
                "description": "Content to write (for write operation) or text to replace with (for edit operation)"
            },
            "replace_text": {
                "type": "string",
                "description": "Target text to be replaced (for edit operation)"
            },
            "start_line": {
                "type": "integer",
                "description": "Start line number, 1-indexed (for read_lines operation)"
            },
            "end_line": {
                "type": "integer",
                "description": "End line number, 1-indexed, inclusive (for read_lines operation)"
            },
            "pattern": {
                "type": "string",
                "description": "Search pattern (for search operation, supports glob)"
            }
        },
        "required": ["operation", "path"]
    }

    def risk(self, arguments: dict) -> str:
        op = arguments.get("operation")
        if op in _READ_OPS:
            return "read"
        if op == "delete":
            return "destructive"
        return "reversible"  # write/edit keep a .octopus-bak backup; mkdir

    async def execute(self, operation: str, path: str, content: str = None, pattern: str = None,
                      replace_text: str = None, start_line: int = None, end_line: int = None, **kwargs) -> dict:
        from config import get_workspace_dir

        WORKSPACE_DIR = get_workspace_dir()

        if not os.path.isabs(path) and not path.startswith("~"):
            path_obj = (WORKSPACE_DIR / path).resolve()
        else:
            path_obj = Path(os.path.expanduser(path)).resolve()
            
        if not path_obj.is_relative_to(WORKSPACE_DIR):
            return {"status": "error", "error": f"Access denied: Path is outside the restricted workspace ({WORKSPACE_DIR.name})"}
            
        path = str(path_obj)

        try:
            if operation == "read":
                return self._read(path)
            elif operation == "read_lines":
                return self._read_lines(path, start_line, end_line)
            elif operation == "write":
                return self._write(path, content or "")
            elif operation == "edit":
                return self._edit(path, replace_text or "", content or "")
            elif operation == "list":
                return self._list(path)
            elif operation == "search":
                return self._search(path, pattern or "*")
            elif operation == "info":
                return self._info(path)
            elif operation == "mkdir":
                return self._mkdir(path)
            elif operation == "delete":
                return self._delete(path)
            else:
                return {"status": "error", "error": f"Unknown operation: {operation}"}
        except PermissionError:
            return {"status": "error", "error": f"Permission denied: {path}"}
        except Exception as e:
            return {"status": "error", "error": str(e)}

    def _read(self, path: str) -> dict:
        if not os.path.exists(path):
            return {"status": "error", "error": f"File not found: {path}"}

        size = os.path.getsize(path)
        if size > 500_000:
            return {"status": "error", "error": f"File too large ({size} bytes). Max 500KB."}

        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                content = f.read()
            return {
                "status": "success",
                "content": content,
                "path": path,
                "size": size,
                "lines": content.count("\n") + 1
            }
        except UnicodeDecodeError:
            return {"status": "error", "error": "Binary file, cannot read as text"}

    def _read_lines(self, path: str, start_line: int, end_line: int) -> dict:
        if not os.path.exists(path):
            return {"status": "error", "error": f"File not found: {path}"}

        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                lines = f.readlines()
            
            total_lines = len(lines)
            start = max(1, start_line or 1) - 1
            end = min(total_lines, end_line or total_lines)
            
            if start > end or start >= total_lines:
                return {"status": "error", "error": f"Invalid line range defined. start={start_line}, end={end_line}, total={total_lines}"}
            
            content = "".join(lines[start:end])
            
            return {
                "status": "success",
                "content": content,
                "path": path,
                "lines_shown": f"{start + 1}-{end}",
                "total_lines": total_lines
            }
        except Exception as e:
             return {"status": "error", "error": f"Error reading lines: {e}"}

    def _write(self, path: str, content: str) -> dict:
        backup = _atomic_write(path, content)
        result = {
            "status": "success",
            "message": f"Written {len(content)} chars to {path}",
            "path": path
        }
        if backup:
            result["backup"] = backup
        return result
        
    def _edit(self, path: str, replace_text: str, content: str) -> dict:
        if not os.path.exists(path):
            return {"status": "error", "error": f"File not found: {path}"}
            
        try:
            with open(path, "r", encoding="utf-8") as f:
                file_content = f.read()
                
            if replace_text not in file_content:
                 return {"status": "error", "error": f"Exact text to replace not found in file: {replace_text[:50]}..."}
                 
            # Do surgical replace (only first occurrence to be safe, or just standard replace)
            new_content = file_content.replace(replace_text, content, 1)
            backup = _atomic_write(path, new_content)

            return {
                "status": "success",
                "message": f"Successfully edited file: {path}",
                "path": path,
                "backup": backup,
            }
        except UnicodeDecodeError:
            return {"status": "error", "error": "Binary file, cannot edit as text"}

    def _list(self, path: str) -> dict:
        if not os.path.exists(path):
            return {"status": "error", "error": f"Directory not found: {path}"}

        entries = []
        try:
            for entry in sorted(os.listdir(path)):
                full = os.path.join(path, entry)
                entry_info = {
                    "name": entry,
                    "type": "directory" if os.path.isdir(full) else "file",
                }
                if os.path.isfile(full):
                    entry_info["size"] = os.path.getsize(full)
                entries.append(entry_info)
        except PermissionError:
            return {"status": "error", "error": f"Permission denied: {path}"}

        return {"status": "success", "path": path, "entries": entries[:100]}

    def _search(self, path: str, pattern: str) -> dict:
        from config import get_workspace_dir
        # The pattern is model-controlled: it must not climb out of the jail.
        if os.path.isabs(pattern) or pattern.startswith("~") or ".." in Path(pattern).parts:
            return {"status": "error", "error": "Search pattern must be relative and must not contain '..'"}
        workspace = get_workspace_dir()
        results = []
        seen = set()
        search_path = os.path.join(path, "**", pattern)
        for match in glob.iglob(search_path, recursive=True):
            resolved = Path(match).resolve()
            # "**/" + a pattern that itself starts with "**/" yields each hit twice.
            if resolved in seen or not resolved.is_relative_to(workspace):
                continue
            seen.add(resolved)
            results.append({
                "path": match,
                "type": "directory" if os.path.isdir(match) else "file"
            })
            if len(results) >= 50:
                break
        return {"status": "success", "matches": results, "count": len(results)}

    def _info(self, path: str) -> dict:
        if not os.path.exists(path):
            return {"status": "error", "error": f"Path not found: {path}"}
        stat = os.stat(path)
        return {
            "status": "success",
            "path": path,
            "type": "directory" if os.path.isdir(path) else "file",
            "size": stat.st_size,
            "modified": stat.st_mtime,
        }

    def _mkdir(self, path: str) -> dict:
        os.makedirs(path, exist_ok=True)
        return {"status": "success", "message": f"Created directory: {path}"}

    def _delete(self, path: str) -> dict:
        if not os.path.exists(path):
            return {"status": "error", "error": f"Path not found: {path}"}
        if os.path.isfile(path):
            os.remove(path)
            return {"status": "success", "message": f"Deleted file: {path}"}
        return {"status": "error", "error": "Use shell for directory deletion (safety measure)"}
