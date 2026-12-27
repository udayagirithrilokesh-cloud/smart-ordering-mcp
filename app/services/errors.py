"""Shared structured exception for both REST routes and MCP tools."""


class ServiceError(Exception):
    def __init__(self, code: str, message: str, http_status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status

    def to_payload(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message}
