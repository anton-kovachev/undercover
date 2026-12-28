import {
  AgentCoreApplication,
  type AgentCoreApplicationProps,
} from "@aws/agentcore-cdk";
import {
  ArnFormat,
  CfnResource,
  Stack,
  Validations,
  type StackProps,
} from "aws-cdk-lib";
import { Construct } from "constructs";
import { execFileSync } from "child_process";
import {
  cpSync,
  existsSync,
  mkdirSync,
  readFileSync,
  rmSync,
  writeFileSync,
} from "fs";
import { join, relative, sep } from "path";
import { parseEnv } from "util";

export interface AgentCoreStackProps extends StackProps {
  /** Props for the AgentCore application, produced by transformAgentCoreJson from agentcore/agentcore.json. */
  application: AgentCoreApplicationProps;
  settingsOverride?: RuntimeSettings;
}

// The agent's settings that aren't secrets, from agentcore/.env.local beside the credentials'
// values, or else from the environment agentcore deploy runs in, so nobody's addresses are
// written into agentcore.json
const SETTINGS = [
  "UNDERCOVER_API",
  "BACKEND_URL",
  "UNDERCOVER_GATEWAY_URL",
  "AWS_REGION",
  "UNDERCOVER_CONTEXT",
  "MODEL_NAME",
  "MODEL_TIMEOUT_SECONDS",
  "AGENT_RUNTIME",
  "OLLAMA_MODEL",
  "UNDERCOVER_MEMORY_BUCKET",
  "UNDERCOVER_MEMORY_VECTOR_BUCKET",
  "UNDERCOVER_MEMORY_INDEX",
  "UNDERCOVER_MEMORY_ENDPOINT",
  "UNDERCOVER_MEMORY_DIMENSION",
  "UNDERCOVER_ITEM_MEMORY_INDEX",
  "UNDERCOVER_MEMORY_ID",
];

const COPILOT_SETTINGS = [
  "UNDERCOVER_API",
  "UNDERCOVER_GATEWAY_URL",
  "AWS_REGION",
  "MODEL_NAME",
  "MODEL_TIMEOUT_SECONDS",
  "UNDERCOVER_COPILOT_MEMORY_BUCKET",
  "UNDERCOVER_COPILOT_MEMORY_PREFIX",
  "UNDERCOVER_COPILOT_VECTOR_BUCKET",
  "UNDERCOVER_COPILOT_VECTOR_INDEX",
  "UNDERCOVER_COPILOT_EMBEDDING_ENDPOINT",
  "UNDERCOVER_COPILOT_EMBEDDING_DIMENSION",
];

const SUMMARY_MEMORY_SETTINGS = [
  "UNDERCOVER_MEMORY_BUCKET",
  "UNDERCOVER_MEMORY_VECTOR_BUCKET",
  "UNDERCOVER_MEMORY_INDEX",
  "UNDERCOVER_MEMORY_ENDPOINT",
  "UNDERCOVER_MEMORY_DIMENSION",
] as const;

const COPILOT_MEMORY_SETTINGS = [
  "UNDERCOVER_COPILOT_MEMORY_BUCKET",
  "UNDERCOVER_COPILOT_MEMORY_PREFIX",
  "UNDERCOVER_COPILOT_VECTOR_BUCKET",
  "UNDERCOVER_COPILOT_VECTOR_INDEX",
  "UNDERCOVER_COPILOT_EMBEDDING_ENDPOINT",
] as const;

type RuntimeSettings = Record<string, string | undefined>;

export interface RuntimePolicyGrant {
  actions: string[];
  resources: string[];
}

/**
 * The stack the AgentCore CLI deploys. Everything declared in agentcore/agentcore.json is
 * created by the AgentCoreApplication construct.
 */
export class AgentCoreStack extends Stack {
  public readonly application: AgentCoreApplication;

  constructor(scope: Construct, id: string, props: AgentCoreStackProps) {
    super(scope, id, props);

    const root = props.application.projectRoot;
    const settings = props.settingsOverride ?? runtimeSettings(root);
    const staged = stageCode(root);
    for (const runtime of props.application.spec.runtimes) {
      runtime.codeLocation = staged as typeof runtime.codeLocation;
      runtime.additionalPolicies = runtime.additionalPolicies?.filter(
        (policy) => policy !== "policy.json",
      );
    }

    this.application = new AgentCoreApplication(
      this,
      "Application",
      props.application,
    );
    useRuntimeV2(this);

    for (const runtime of props.application.spec.runtimes) {
      const gateway = gatewayResource(settings);
      this.application.runtime(runtime.name).grant(
        ["bedrock-agentcore:InvokeGateway"],
        [
          this.formatArn({
            service: "bedrock-agentcore",
            region: gateway.region,
            resource: "gateway",
            resourceName: gateway.id,
            arnFormat: ArnFormat.SLASH_RESOURCE_NAME,
          }),
        ],
      );
      const copilot = runtime.name === "copilot";
      const runtimeSettings = copilot ? COPILOT_SETTINGS : SETTINGS;
      const grants = copilot
        ? copilotRuntimePolicyGrants(settings, this.partition, this.account)
        : runtimePolicyGrants(settings, this.partition, this.account);
      for (const name of runtimeSettings) {
        const value = settings[name];
        if (value) {
          this.application
            .runtime(runtime.name)
            .addEnvironmentVariable(name, value);
        }
      }
      for (const grant of grants) {
        this.application
          .runtime(runtime.name)
          .grant(grant.actions, grant.resources);
      }
    }
  }
}

function runtimeSettings(root: string): RuntimeSettings {
  const localFile = join(root, "agentcore", ".env.local");
  const local = existsSync(localFile)
    ? parseEnv(readFileSync(localFile, "utf8"))
    : {};
  const names = [...new Set([...SETTINGS, ...COPILOT_SETTINGS])];
  return Object.fromEntries(
    names.map((name) => [name, local[name] ?? process.env[name]]),
  );
}

/**
 * Put every runtime in the stack on Runtime's platform version V2, which starts each new
 * session from a snapshot taken after the code's import. The CLI has no setting for it yet,
 * so this sets the CloudFormation property on the runtime the construct makes.
 */
function useRuntimeV2(stack: Stack): void {
  for (const child of stack.node.findAll()) {
    if (
      CfnResource.isCfnResource(child) &&
      child.cfnResourceType === "AWS::BedrockAgentCore::Runtime"
    ) {
      child.addPropertyOverride("PlatformVersion", "V2");
      // The CDK's copy of CloudFormation's schema predates the property, and warns
      Validations.of(child).acknowledge({
        id: "CloudFormation-Validate::F3002",
        reason: "The CDK predates PlatformVersion",
      });
    }
  }
}

/** Parse the configured Gateway endpoint into its exact region and resource ID. */
export function gatewayResource(settings: RuntimeSettings): {
  id: string;
  region: string;
} {
  const gatewayUrl = settings.UNDERCOVER_GATEWAY_URL?.trim();
  if (!gatewayUrl) {
    throw new Error("Runtime requires UNDERCOVER_GATEWAY_URL.");
  }

  let endpoint: URL;
  try {
    endpoint = new URL(gatewayUrl);
  } catch {
    throw new Error("Invalid Runtime setting UNDERCOVER_GATEWAY_URL.");
  }
  const match =
    /^([a-z0-9][a-z0-9-]*)\.gateway\.bedrock-agentcore\.([a-z0-9-]+)\.amazonaws\.com(?:\.cn)?$/i.exec(
      endpoint.hostname,
    );
  if (
    endpoint.protocol !== "https:" ||
    endpoint.username ||
    endpoint.password ||
    endpoint.search ||
    endpoint.hash ||
    !["/mcp", "/mcp/"].includes(endpoint.pathname) ||
    !match
  ) {
    throw new Error("Invalid Runtime setting UNDERCOVER_GATEWAY_URL.");
  }

  const [, id, region] = match;
  const configuredRegion = settings.AWS_REGION?.trim() || "eu-north-1";
  if (configuredRegion !== region) {
    throw new Error("AWS_REGION must match the configured Gateway region.");
  }
  return { id, region };
}

/** Build least-privilege policy grants from the Runtime's configured memory resources. */
export function runtimePolicyGrants(
  settings: RuntimeSettings,
  partition: string,
  account: string,
): RuntimePolicyGrant[] {
  const configuredSettings = SUMMARY_MEMORY_SETTINGS.filter((name) =>
    Boolean(settings[name]?.trim()),
  );
  const itemIndex = settings.UNDERCOVER_ITEM_MEMORY_INDEX?.trim();
  if (configuredSettings.length === 0 && !itemIndex) {
    return [];
  }

  const missing = SUMMARY_MEMORY_SETTINGS.filter(
    (name) => !settings[name]?.trim(),
  );
  if (missing.length > 0) {
    throw new Error(
      `Incomplete Runtime memory configuration: ${missing.join(", ")}.`,
    );
  }

  const bucket = requireSetting(
    settings,
    "UNDERCOVER_MEMORY_BUCKET",
    /^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$/,
  );
  const vectorBucket = requireSetting(
    settings,
    "UNDERCOVER_MEMORY_VECTOR_BUCKET",
    /^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$/,
  );
  const summaryIndex = requireSetting(
    settings,
    "UNDERCOVER_MEMORY_INDEX",
    /^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$/,
  );
  const endpoint = requireSetting(
    settings,
    "UNDERCOVER_MEMORY_ENDPOINT",
    /^[a-zA-Z0-9][a-zA-Z0-9-]{0,62}$/,
  );
  requireSetting(settings, "UNDERCOVER_MEMORY_DIMENSION", /^[1-9]\d*$/);

  const indexes = [summaryIndex];
  if (itemIndex) {
    if (!/^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$/.test(itemIndex)) {
      throw new Error("Invalid Runtime setting UNDERCOVER_ITEM_MEMORY_INDEX.");
    }
    if (itemIndex === summaryIndex) {
      throw new Error(
        "UNDERCOVER_ITEM_MEMORY_INDEX must differ from UNDERCOVER_MEMORY_INDEX.",
      );
    }
    indexes.push(itemIndex);
  }

  const region = settings.AWS_REGION?.trim() || "eu-north-1";
  if (!/^[a-z]{2}(?:-[a-z0-9]+)+-\d+$/.test(region)) {
    throw new Error("Invalid Runtime setting AWS_REGION.");
  }
  const vectors = indexes.map(
    (index) =>
      `arn:${partition}:s3vectors:${region}:${account}:bucket/${vectorBucket}/index/${index}`,
  );
  return [
    {
      actions: ["s3:ListBucketVersions"],
      resources: [`arn:${partition}:s3:::${bucket}`],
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
        `arn:${partition}:s3:::${bucket}/customers/*/claim/*`,
        `arn:${partition}:s3:::${bucket}/customers/*/items/*`,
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
      resources: vectors,
    },
    {
      actions: ["sagemaker:InvokeEndpoint"],
      resources: [
        `arn:${partition}:sagemaker:${region}:${account}:endpoint/${endpoint}`,
      ],
    },
  ];
}

/** Build the Copilot's grants only for its configured handler-memory resources. */
export function copilotRuntimePolicyGrants(
  settings: RuntimeSettings,
  partition: string,
  account: string,
): RuntimePolicyGrant[] {
  const configured = [
    ...COPILOT_MEMORY_SETTINGS,
    "UNDERCOVER_COPILOT_EMBEDDING_DIMENSION",
  ].some((name) => Boolean(settings[name]?.trim()));
  if (!configured) {
    return [];
  }
  const missing = COPILOT_MEMORY_SETTINGS.filter(
    (name) => !settings[name]?.trim(),
  );
  if (missing.length > 0) {
    throw new Error(
      `Incomplete Copilot memory configuration: ${missing.join(", ")}.`,
    );
  }

  const bucket = requireSetting(
    settings,
    "UNDERCOVER_COPILOT_MEMORY_BUCKET",
    /^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$/,
  );
  const prefix = requireSetting(
    settings,
    "UNDERCOVER_COPILOT_MEMORY_PREFIX",
    /^[A-Za-z0-9._/-]+$/,
  );
  if (
    prefix.startsWith("/") ||
    prefix.split("/").some((part) => !part || part === "." || part === "..") ||
    prefix.split("/", 1)[0] === "customers"
  ) {
    throw new Error("Invalid Copilot handler-memory prefix.");
  }
  const vectorBucket = requireSetting(
    settings,
    "UNDERCOVER_COPILOT_VECTOR_BUCKET",
    /^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$/,
  );
  const index = requireSetting(
    settings,
    "UNDERCOVER_COPILOT_VECTOR_INDEX",
    /^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$/,
  );
  const endpoint = requireSetting(
    settings,
    "UNDERCOVER_COPILOT_EMBEDDING_ENDPOINT",
    /^[a-zA-Z0-9][a-zA-Z0-9-]{0,62}$/,
  );
  if (
    index === settings.UNDERCOVER_MEMORY_INDEX?.trim() ||
    endpoint === settings.UNDERCOVER_MEMORY_ENDPOINT?.trim()
  ) {
    throw new Error("Copilot memory must be separate from claim memory.");
  }
  const dimension = settings.UNDERCOVER_COPILOT_EMBEDDING_DIMENSION?.trim();
  if (dimension && !/^[1-9]\d{0,3}$/.test(dimension)) {
    throw new Error("Invalid Copilot embedding dimension.");
  }
  if (dimension && Number(dimension) > 4096) {
    throw new Error("Invalid Copilot embedding dimension.");
  }
  const region = settings.AWS_REGION?.trim() || "eu-north-1";
  if (!/^[a-z]{2}(?:-[a-z0-9]+)+-\d+$/.test(region)) {
    throw new Error("Invalid Runtime setting AWS_REGION.");
  }
  return [
    {
      actions: ["s3:GetObject", "s3:PutObject"],
      resources: [`arn:${partition}:s3:::${bucket}/${prefix}/handlers/*`],
    },
    {
      actions: ["s3vectors:PutVectors", "s3vectors:QueryVectors"],
      resources: [
        `arn:${partition}:s3vectors:${region}:${account}:bucket/${vectorBucket}/index/${index}`,
      ],
    },
    {
      actions: ["sagemaker:InvokeEndpoint"],
      resources: [
        `arn:${partition}:sagemaker:${region}:${account}:endpoint/${endpoint}`,
      ],
    },
  ];
}

function requireSetting(
  settings: RuntimeSettings,
  name: string,
  pattern: RegExp,
): string {
  const value = settings[name]?.trim();
  if (!value || !pattern.test(value)) {
    throw new Error(`Invalid Runtime setting ${name}.`);
  }
  return value;
}

/**
 * Stage the runtime entry point, agent and minimal imported backend helpers. Its dependency
 * manifest pins the runtime group to uv.lock's versions, and the stage remains outside the
 * AgentCore CLI's dependency-install directory.
 */
export function stageCode(root: string): string {
  const staged = join(root, "agentcore", ".cache", "runtime-package");
  rmSync(staged, { recursive: true, force: true });
  copyCode(join(root, "runtime"), staged);
  copyCode(join(root, "agent"), join(staged, "agent"));
  copyCode(join(root, "copilot"), join(staged, "copilot"));
  copyBackendHelpers(root, join(staged, "backend"));
  mkdirSync(join(staged, "backend", "instructions"), { recursive: true });
  cpSync(
    join(root, "backend", "instructions", "copilot.md"),
    join(staged, "backend", "instructions", "copilot.md"),
  );
  const exported = execFileSync(
    "uv",
    [
      "export",
      "--locked",
      "--only-group",
      "runtime",
      "--no-hashes",
      "--no-emit-project",
      "--no-header",
      "--no-annotate",
    ],
    { cwd: root, encoding: "utf8" },
  );
  const packages = exported
    .split("\n")
    .map((line) => line.trim())
    .filter((line) => line && !line.startsWith("#"));
  const pyproject = [
    "[project]",
    'name = "undercover-agent"',
    'version = "0.1.0"',
    'requires-python = ">=3.12"',
    `dependencies = ${JSON.stringify(packages)}`,
    "",
  ];
  writeFileSync(join(staged, "pyproject.toml"), pyproject.join("\n"));
  return staged;
}

function copyBackendHelpers(root: string, destination: string): void {
  mkdirSync(destination, { recursive: true });
  const files = [
    "__init__.py",
    "claim_coordination.py",
    "claims.py",
    "copilot.py",
    "database.py",
    "documents.py",
    "item_backfill.py",
    "item_memory.py",
    "memory.py",
    "models.py",
    "observability.py",
    "pg_pool.py",
    "reference.py",
    "work_coordination.py",
    "workflow.py",
  ];
  for (const file of files) {
    cpSync(join(root, "backend", file), join(destination, file));
  }
}

/** Copy a folder of Python code, leaving out its tests and caches. */
function copyCode(from: string, to: string): void {
  cpSync(from, to, {
    recursive: true,
    filter: (path) => {
      const parts = relative(from, path).split(sep);
      return !parts.some(
        (part) =>
          part === "tests" ||
          part === "__pycache__" ||
          part === ".env" ||
          part.startsWith(".env."),
      );
    },
  });
}
