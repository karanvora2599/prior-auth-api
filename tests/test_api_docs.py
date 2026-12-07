def test_the_openapi_document_builds_and_documents_errors(client):
    spec = client.get("/openapi.json").json()

    submit = spec["paths"]["/v1/office/requests"]["post"]
    assert {"200", "201", "422"} <= set(submit["responses"])
    assert "ProblemOut" in spec["components"]["schemas"]
    header_names = {p["name"] for p in submit["parameters"] if p["in"] == "header"}
    assert "Idempotency-Key" in header_names
