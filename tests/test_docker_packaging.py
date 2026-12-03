from __future__ import annotations

import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


class DockerPackagingTests(unittest.TestCase):
    def test_dockerfile_security_and_healthcheck(self) -> None:
        dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("USER mediagent", dockerfile)
        self.assertIn("HEALTHCHECK", dockerfile)
        self.assertIn("/api/health", dockerfile)
        self.assertIn("mediagent", dockerfile)
        self.assertIn("serve", dockerfile)
        self.assertIn("--extra", dockerfile)

    def test_dockerignore_excludes_private_state(self) -> None:
        ignore = (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8")
        for entry in (".env", "data", "library", "*.sqlite3", ".git"):
            self.assertIn(entry, ignore)

    def test_docker_compose_and_env_example(self) -> None:
        compose = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
        self.assertIn("/api/health", compose)
        self.assertIn(":/data", compose)
        self.assertIn(":/library", compose)
        self.assertIn("required: false", compose)

        env_example = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
        self.assertIn("MEDIAGENT_PORT=8080", env_example)
        self.assertIn("MEDIAGENT_MAX_VIDEO_BYTES=17179869184", env_example)

        deploy_doc = (REPO_ROOT / "docs" / "docker-deploy.md").read_text(encoding="utf-8")
        self.assertIn("docker compose up -d", deploy_doc)
        self.assertIn("Immich", deploy_doc)


if __name__ == "__main__":
    unittest.main()
