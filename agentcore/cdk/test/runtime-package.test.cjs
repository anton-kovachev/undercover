const assert = require("node:assert/strict");
const { execFileSync } = require("node:child_process");
const { readFileSync, existsSync, rmSync } = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const { ArnFormat, App, Stack } = require("aws-cdk-lib");
const { transformAgentCoreJson } = require("@aws/agentcore-cdk");

const {
  AgentCoreStack,
  copilotRuntimePolicyGrants,
  gatewayResource,
  runtimePolicyGrants,
  stageCode,
} = require("../dist/lib/cdk-stack.js");
const projectRoot = path.resolve(__dirname, "../../..");
const gatewaySettings = {
  UNDERCOVER_GATEWAY_URL:
    "https://fixture-gateway.gateway.bedrock-agentcore.eu-north-1.amazonaws.com/mcp",
  AWS_REGION: "eu-north-1",
};

const summarySettings = {
  UNDERCOVER_MEMORY_BUCKET: "undercover-memory-fixture",
  UNDERCOVER_MEMORY_VECTOR_BUCKET: "undercover-vectors-fixture",
  UNDERCOVER_MEMORY_INDEX: "claim-summaries",
  UNDERCOVER_MEMORY_ENDPOINT: "embedding-fixture",
  UNDERCOVER_MEMORY_DIMENSION: "384",
};

const copilotMemorySettings = {
  UNDERCOVER_COPILOT_MEMORY_BUCKET: "undercover-copilot-memory-fixture",
  UNDERCOVER_COPILOT_MEMORY_PREFIX: "copilot/handler",
  UNDERCOVER_COPILOT_VECTOR_BUCKET: "undercover-copilot-vectors-fixture",
  UNDERCOVER_COPILOT_VECTOR_INDEX: "handler-facts",
  UNDERCOVER_COPILOT_EMBEDDING_ENDPOINT: "copilot-embedding-fixture",
  UNDERCOVER_COPILOT_EMBEDDING_DIMENSION: "1024",
};

const runtimeSmoke = `
import importlib
import os
import runpy
import socket
import time
from contextlib import contextmanager, nullcontext
from unittest.mock import patch

import boto3
from agent.checkpoint import FencedPostgresSaver
from backend.workflow import WorkflowError

os.environ.update({
    "AWS_REGION": "eu-north-1",
    "DURABLE_CHECKPOINTER": "memory",
    "OPENROUTER_API_KEY": "runtime-package-stand-in",
    "PYTHON_DOTENV_DISABLED": "1",
    "UNDERCOVER_API": "http://127.0.0.1:8000",
    "UNDERCOVER_GATEWAY_URL": "https://fixture-gateway.gateway.bedrock-agentcore.eu-north-1.amazonaws.com/mcp",
    "UNDERCOVER_MEMORY_BUCKET": "undercover-fixture",
    "UNDERCOVER_MEMORY_VECTOR_BUCKET": "undercover-vectors-fixture",
    "UNDERCOVER_MEMORY_INDEX": "claim-summaries",
    "UNDERCOVER_MEMORY_ENDPOINT": "embedding-fixture",
    "UNDERCOVER_MEMORY_DIMENSION": "2",
    "UNDERCOVER_ITEM_MEMORY_INDEX": "claim-items",
})
for name in list(os.environ):
    if name.startswith("AGENTCORE_CREDENTIAL_") and name.endswith("_NAME"):
        os.environ.pop(name)
os.environ.pop("UNDERCOVER_API_KEY", None)

modules = (
    "main",
    "agent.entrypoint",
    "agent.graph",
    "agent.worker",
    "agent.service",
    "agent.claim_lease",
    "agent.memory",
    "agent.dispatcher",
    "agent.improver",
    "agent.item_backfill",
    "agent.reconcile",
    "copilot.entrypoint",
    "copilot.graph",
    "copilot.api",
    "backend.observability",
    "copilot.tools",
    "copilot.context",
    "copilot.memory",
)

def deny_network(*_args, **_kwargs):
    raise AssertionError("Runtime import attempted a network connection")

sessions = []

class SessionStandIn:
    def __init__(self, region_name):
        assert region_name == "eu-north-1"
        self.clients = []
        sessions.append(self)

    def client(self, name):
        self.clients.append(name)
        return object()

with (
    patch.object(boto3, "Session", SessionStandIn),
    patch.object(socket, "create_connection", side_effect=deny_network),
    patch.object(socket, "getaddrinfo", side_effect=deny_network),
):
    for module in modules:
        importlib.import_module(module)
    copilot_app = importlib.import_module("copilot.entrypoint")
    assert copilot_app.invoke({"operation": "health"}) == {"healthy": True}
    assert "UNDERCOVER_API_KEY" not in os.environ
    bootstrap = runpy.run_path("copilot.py", run_name="copilot_package_check")
    assert bootstrap["app"] is copilot_app.app
    assert importlib.import_module("agent.memory").memory_from_env() is not None
    assert importlib.import_module("agent.item_memory").item_memory_from_env() is not None
    assert len(sessions) == 2
    assert sessions[0].clients == ["s3", "s3vectors", "sagemaker-runtime"]
    assert sessions[1].clients == ["s3", "s3vectors", "sagemaker-runtime"]

class Cursor:
    def __init__(self, pool):
        self.pool = pool
        self.row = None

    def execute(self, query, params=()):
        if "UPDATE work_coordination" in query:
            self.row = {"singleton_id": 1}
        elif "UPDATE claims SET status = status" in query:
            self.row = {"claim_id": params[0]}
        elif "FROM claim_work_capabilities" in query:
            claim_id, token = params
            self.row = (
                {
                    "claim_id": claim_id,
                    "token": token,
                    "kind": "direct",
                    "work_id": None,
                    "work_token": None,
                    "heartbeat_at_us": int(time.time() * 1_000_000),
                }
                if claim_id == self.pool.claim_id
                and token == self.pool.current_token
                else None
            )
        elif "SELECT thread_id FROM claims" in query:
            self.row = {"thread_id": self.pool.thread_id}
        else:
            raise AssertionError(f"Unexpected checkpoint query: {query}")
        return self

    def fetchone(self):
        return self.row

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

class Connection:
    def __init__(self, pool):
        self.pool = pool

    def transaction(self):
        return nullcontext()

    def cursor(self, **_kwargs):
        return Cursor(self.pool)

class Pool:
    def __init__(self, token):
        self.claim_id = "CLM-RUNTIME"
        self.thread_id = "runtime-checkpoint"
        self.current_token = token

    @contextmanager
    def connection(self):
        yield Connection(self)

with FencedPostgresSaver(
    Pool("issued-stand-in"), "CLM-RUNTIME", "runtime-checkpoint", "issued-stand-in"
)._cursor(pipeline=True):
    pass

try:
    with FencedPostgresSaver(
        Pool("issued-stand-in"), "CLM-RUNTIME", "runtime-checkpoint", "stale-stand-in"
    )._cursor(pipeline=True):
        raise AssertionError("A stale checkpoint owner was accepted")
except WorkflowError as error:
    assert error.status_code == 409
`;

test("memory IAM grants are absent when memory is disabled", () => {
  assert.deepEqual(runtimePolicyGrants({}, "aws", "123456789012"), []);
  assert.deepEqual(copilotRuntimePolicyGrants({}, "aws", "123456789012"), []);
});

test("Copilot IAM grants are restricted to its handler-memory resources", () => {
  assert.deepEqual(
    copilotRuntimePolicyGrants(copilotMemorySettings, "aws", "123456789012"),
    [
      {
        actions: ["s3:GetObject", "s3:PutObject"],
        resources: [
          "arn:aws:s3:::undercover-copilot-memory-fixture/copilot/handler/handlers/*",
        ],
      },
      {
        actions: ["s3vectors:PutVectors", "s3vectors:QueryVectors"],
        resources: [
          "arn:aws:s3vectors:eu-north-1:123456789012:bucket/undercover-copilot-vectors-fixture/index/handler-facts",
        ],
      },
      {
        actions: ["sagemaker:InvokeEndpoint"],
        resources: [
          "arn:aws:sagemaker:eu-north-1:123456789012:endpoint/copilot-embedding-fixture",
        ],
      },
    ],
  );
  assert.throws(
    () =>
      copilotRuntimePolicyGrants(
        { UNDERCOVER_COPILOT_MEMORY_BUCKET: "partial-bucket" },
        "aws",
        "123456789012",
      ),
    /UNDERCOVER_COPILOT_MEMORY_PREFIX/,
  );
  assert.throws(
    () =>
      copilotRuntimePolicyGrants(
        {
          ...copilotMemorySettings,
          UNDERCOVER_COPILOT_MEMORY_PREFIX: "customers",
        },
        "aws",
        "123456789012",
      ),
    /prefix/,
  );
  assert.throws(
    () =>
      copilotRuntimePolicyGrants(
        {
          ...copilotMemorySettings,
          UNDERCOVER_COPILOT_EMBEDDING_DIMENSION: "4097",
        },
        "aws",
        "123456789012",
      ),
    /dimension/,
  );
});

test("Gateway resource is derived from the configured endpoint", () => {
  const gateway = gatewayResource(gatewaySettings);
  assert.deepEqual(gateway, {
    id: "fixture-gateway",
    region: "eu-north-1",
  });
  const stack = new Stack(new App(), "GatewayPolicyFixture", {
    env: { account: "123456789012", region: "eu-north-1" },
  });
  const gatewayArn = stack.formatArn({
    service: "bedrock-agentcore",
    region: gateway.region,
    resource: "gateway",
    resourceName: gateway.id,
    arnFormat: ArnFormat.SLASH_RESOURCE_NAME,
  });
  assert.match(
    gatewayArn,
    /bedrock-agentcore:eu-north-1:123456789012:gateway\/fixture-gateway$/,
  );
  assert.doesNotMatch(gatewayArn, /\*/);
  assert.throws(() => gatewayResource({}), /UNDERCOVER_GATEWAY_URL/);
  assert.throws(
    () => gatewayResource({ ...gatewaySettings, AWS_REGION: "eu-west-1" }),
    /must match/,
  );
  assert.throws(
    () =>
      gatewayResource({
        ...gatewaySettings,
        UNDERCOVER_GATEWAY_URL: "https://example.com/mcp",
      }),
    /UNDERCOVER_GATEWAY_URL/,
  );
});

test("memory IAM grants use configured resources and the default region", () => {
  assert.deepEqual(
    runtimePolicyGrants(summarySettings, "aws", "123456789012"),
    [
      {
        actions: ["s3:ListBucketVersions"],
        resources: ["arn:aws:s3:::undercover-memory-fixture"],
      },
      {
        actions: [
          "s3:GetObject",
          "s3:GetObjectVersion",
          "s3:PutObject",
          "s3:DeleteObject",
          "s3:DeleteObjectVersion",
        ],
        resources: [
          "arn:aws:s3:::undercover-memory-fixture/customers/*/claim/*",
          "arn:aws:s3:::undercover-memory-fixture/customers/*/items/*",
        ],
      },
      {
        actions: [
          "s3vectors:PutVectors",
          "s3vectors:GetVectors",
          "s3vectors:QueryVectors",
          "s3vectors:DeleteVectors",
          "s3vectors:ListVectors",
        ],
        resources: [
          "arn:aws:s3vectors:eu-north-1:123456789012:bucket/undercover-vectors-fixture/index/claim-summaries",
        ],
      },
      {
        actions: ["sagemaker:InvokeEndpoint"],
        resources: [
          "arn:aws:sagemaker:eu-north-1:123456789012:endpoint/embedding-fixture",
        ],
      },
    ],
  );
});

test("item memory adds only its distinct configured vector index and honors region overrides", () => {
  const grants = runtimePolicyGrants(
    {
      ...summarySettings,
      AWS_REGION: "eu-west-1",
      UNDERCOVER_ITEM_MEMORY_INDEX: "claim-items",
    },
    "aws",
    "123456789012",
  );
  assert.deepEqual(grants[2].resources, [
    "arn:aws:s3vectors:eu-west-1:123456789012:bucket/undercover-vectors-fixture/index/claim-summaries",
    "arn:aws:s3vectors:eu-west-1:123456789012:bucket/undercover-vectors-fixture/index/claim-items",
  ]);
  assert.equal(
    grants[3].resources[0],
    "arn:aws:sagemaker:eu-west-1:123456789012:endpoint/embedding-fixture",
  );
});

test("partial, duplicate and wildcard memory settings are rejected", () => {
  assert.throws(
    () =>
      runtimePolicyGrants(
        { UNDERCOVER_MEMORY_BUCKET: "bucket" },
        "aws",
        "123456789012",
      ),
    /UNDERCOVER_MEMORY_VECTOR_BUCKET/,
  );
  assert.throws(
    () =>
      runtimePolicyGrants(
        { UNDERCOVER_ITEM_MEMORY_INDEX: "claim-items" },
        "aws",
        "123456789012",
      ),
    /UNDERCOVER_MEMORY_BUCKET/,
  );
  assert.throws(
    () =>
      runtimePolicyGrants(
        {
          ...summarySettings,
          UNDERCOVER_ITEM_MEMORY_INDEX: summarySettings.UNDERCOVER_MEMORY_INDEX,
        },
        "aws",
        "123456789012",
      ),
    /must differ/,
  );
  assert.throws(
    () =>
      runtimePolicyGrants(
        { ...summarySettings, UNDERCOVER_MEMORY_BUCKET: "bucket-*" },
        "aws",
        "123456789012",
      ),
    /UNDERCOVER_MEMORY_BUCKET/,
  );
});

test("deployment package includes runtime, agent, and only required backend helpers", () => {
  const staged = stageCode(projectRoot);
  try {
    for (const file of [
      "main.py",
      "agent/checkpoint.py",
      "agent/graph.py",
      "agent/worker.py",
      "agent/service.py",
      "agent/claim_lease.py",
      "agent/memory.py",
      "copilot.py",
      "copilot/__init__.py",
      "copilot/entrypoint.py",
      "copilot/api.py",
      "copilot/context.py",
      "copilot/graph.py",
      "copilot/iam.py",
      "copilot/memory.py",
      "copilot/tools.py",
      "backend/copilot.py",
      "backend/instructions/copilot.md",
      "backend/__init__.py",
      "backend/claim_coordination.py",
      "backend/claims.py",
      "backend/database.py",
      "backend/documents.py",
      "backend/item_backfill.py",
      "backend/item_memory.py",
      "backend/memory.py",
      "backend/models.py",
      "backend/pg_pool.py",
      "backend/reference.py",
      "backend/work_coordination.py",
      "backend/workflow.py",
      "policy.json",
      "pyproject.toml",
    ]) {
      assert.equal(
        existsSync(path.join(staged, file)),
        true,
        `${file} should be staged`,
      );
    }
    for (const file of [
      "runtime/policy.json",
      "backend/main.py",
      "backend/tests",
      "agent/tests",
      "data",
      ".env",
      ".env.local",
    ]) {
      assert.equal(
        existsSync(path.join(staged, file)),
        false,
        `${file} should not be staged`,
      );
    }
    const exported = readFileSync(path.join(staged, "pyproject.toml"), "utf8");
    assert.match(exported, /bedrock-agentcore==/);
    assert.match(exported, /psycopg==/);
    const projectDependencies = readFileSync(
      path.join(projectRoot, "pyproject.toml"),
      "utf8",
    ).split("[dependency-groups]")[0];
    assert.match(
      projectDependencies,
      /"bedrock-agentcore>=1\.24\.0,<1\.25\.0"/,
    );
    execFileSync(
      "uv",
      [
        "run",
        "--project",
        projectRoot,
        "--isolated",
        "--only-group",
        "runtime",
        "python",
        "-c",
        runtimeSmoke,
      ],
      { cwd: staged, encoding: "utf8" },
    );
  } finally {
    rmSync(staged, { recursive: true, force: true });
  }
});

test("static policy does not grant broad Gateway access", () => {
  const policy = JSON.parse(
    readFileSync(path.join(projectRoot, "runtime/policy.json"), "utf8"),
  );
  assert.deepEqual(policy.Statement, []);
  assert.doesNotMatch(JSON.stringify(policy), /gateway\/.*\*/);
});

test("synthesis omits the empty static policy and attaches only the configured Gateway policy", () => {
  const outdir = path.join(
    projectRoot,
    "agentcore",
    ".cache",
    `policy-synthesis-${process.pid}`,
  );
  const staged = path.join(
    projectRoot,
    "agentcore",
    ".cache",
    "runtime-package",
  );
  assert.equal(existsSync(outdir), false);
  const rawConfig = JSON.parse(
    readFileSync(path.join(projectRoot, "agentcore/agentcore.json"), "utf8"),
  );
  const credentials = Object.fromEntries(
    rawConfig.credentials.map((credential) => [
      credential.name,
      {
        credentialProviderArn:
          "arn:aws:bedrock-agentcore:eu-north-1:123456789012:credential-provider/fixture",
      },
    ]),
  );
  const application = transformAgentCoreJson(rawConfig, {
    projectRoot,
    credentials,
  });
  try {
    const app = new App({ outdir });
    new AgentCoreStack(app, "RuntimePolicySynthesis", {
      env: { account: "123456789012", region: "eu-north-1" },
      application,
      settingsOverride: {
        ...gatewaySettings,
        ...summarySettings,
        ...copilotMemorySettings,
      },
    });
    const assembly = app.synth();
    const templatePath = path.join(outdir, assembly.stacks[0].templateFile);
    const template = JSON.parse(readFileSync(templatePath, "utf8"));
    const runtimes = Object.values(template.Resources).filter(
      (resource) => resource.Type === "AWS::BedrockAgentCore::Runtime",
    );
    assert.equal(runtimes.length, 2);
    assert.ok(
      runtimes.every((runtime) => runtime.Properties.PlatformVersion === "V2"),
    );
    const policies = Object.values(template.Resources)
      .filter(
        (resource) =>
          resource.Type === "AWS::IAM::Policy" ||
          resource.Type === "AWS::IAM::Role",
      )
      .flatMap((resource) => {
        if (resource.Type === "AWS::IAM::Policy") {
          return [resource.Properties.PolicyDocument];
        }
        return (resource.Properties.Policies ?? []).map(
          (policy) => policy.PolicyDocument,
        );
      });
    assert.ok(policies.length > 0);
    for (const policy of policies) {
      assert.ok(policy.Statement.length > 0);
    }
    const gatewayStatement = policies
      .flatMap((policy) => policy.Statement)
      .find((statement) =>
        JSON.stringify(statement.Action).includes(
          "bedrock-agentcore:InvokeGateway",
        ),
      );
    assert.ok(gatewayStatement);
    const gatewayResource = JSON.stringify(gatewayStatement.Resource);
    assert.match(gatewayResource, /fixture-gateway/);
    assert.doesNotMatch(gatewayResource, /\*/);
    const serializedPolicies = JSON.stringify(policies);
    for (const resourceFragment of [
      "s3:::undercover-memory-fixture/customers/*/claim/*",
      "s3:::undercover-memory-fixture/customers/*/items/*",
      "s3vectors:eu-north-1:123456789012:bucket/undercover-vectors-fixture/index/claim-summaries",
      "s3:::undercover-copilot-memory-fixture/copilot/handler/handlers/*",
      "s3vectors:eu-north-1:123456789012:bucket/undercover-copilot-vectors-fixture/index/handler-facts",
      "sagemaker:eu-north-1:123456789012:endpoint/copilot-embedding-fixture",
    ]) {
      assert.equal(serializedPolicies.split(resourceFragment).length - 1, 1);
    }
  } finally {
    rmSync(outdir, { recursive: true, force: true });
    rmSync(staged, { recursive: true, force: true });
  }
});
