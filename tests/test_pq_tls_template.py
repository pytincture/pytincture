"""Negative cases keep the hybrid TLS proxy validator from silently passing."""

import importlib.util
from pathlib import Path

import pytest


pytest.importorskip("guardpycfn", reason="CloudFormation checks use optional deployment tooling")
ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("pq_tls_template", ROOT / "scripts/validate_pq_tls_template.py")
validator = importlib.util.module_from_spec(spec)
spec.loader.exec_module(validator)
TEMPLATE = (ROOT / "deploy/pq-tls-nginx/template.yaml").read_text()


def test_hybrid_tls_template_passes():
    validator.validate_rules(TEMPLATE)


@pytest.mark.parametrize("before,after", [
    # The NLB terminates TLS instead of passing it to Nginx.
    ("      LoadBalancerArn: !Ref LoadBalancer\n      Protocol: TCP",
     "      LoadBalancerArn: !Ref LoadBalancer\n      Protocol: TLS"),
    # Proxy protocol off on the target group while Nginx expects it.
    ("- Key: proxy_protocol_v2.enabled\n          Value: 'true'",
     "- Key: proxy_protocol_v2.enabled\n          Value: 'false'"),
    # A TLS health check can't negotiate a hybrid-only group.
    ("HealthCheckProtocol: TCP", "HealthCheckProtocol: HTTPS"),
    # PyTincture published next to Nginx.
    ("        - Name: pytincture\n          Image: !Ref PytinctureImage\n",
     "        - Name: pytincture\n          Image: !Ref PytinctureImage\n"
     "          PortMappings:\n            - ContainerPort: 8070\n"),
    # The task open to the internet rather than only to the NLB.
    ("          SourceSecurityGroupId: !Ref LoadBalancerSecurityGroup",
     "          CidrIp: 0.0.0.0/0"),
    # A plain-HTTP listener forwarding somewhere other than the redirect port.
    ("      Protocol: TCP\n      Port: 80\n      DefaultActions:",
     "      Protocol: TCP\n      Port: 8070\n      DefaultActions:"),
    # Nginx told not to expect proxy protocol.
    ("            - Name: PROXY_PROTOCOL\n              Value: 'on'",
     "            - Name: PROXY_PROTOCOL\n              Value: 'off'"),
])
def test_unsafe_changes_fail(before, after):
    assert before in TEMPLATE
    with pytest.raises(ValueError, match="did not pass"):
        # Changing a single resource must be enough to fail.
        validator.validate_rules(TEMPLATE.replace(before, after, 1))
