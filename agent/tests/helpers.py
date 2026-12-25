from agent.api import BackendApi


def start_direct_claim(api: BackendApi, claim_id: str) -> BackendApi:
    """Start a claim through the direct endpoint and bind its issued capability."""
    started = api.start_direct_claim(claim_id)
    return api.for_claim(claim_id, str(started["claim_lease_token"]))


def take_signed_off_claim(api: BackendApi, claim_id: str) -> BackendApi:
    """Take a saved graph after handler sign-off and bind its issued capability."""
    claim = api.take_signed_off_claim(claim_id)
    return api.for_claim(claim_id, str(claim["claim_lease_token"]))


def take_sent_back_claim(
    api: BackendApi, claim_id: str, lease_token: str
) -> BackendApi:
    """Take a sent-back claim and bind its newly issued capability."""
    claim = api.take_sent_back_claim(claim_id, lease_token)
    return api.for_claim(claim_id, str(claim["claim_lease_token"]))
