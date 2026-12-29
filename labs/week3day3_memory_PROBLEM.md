# We have a problem when setting up AgentCore memory needed for the Part4 section of week3day3 juniper lab and the juniper labes after it

The problem is related with our Amazon Account level permissions over AgentCore memory and cannot be resolved in a reasonable time. Therefore we would like to change the memory used by the Amazon AgentCode agent from AgentCore memory to Amazon S3 Vector storage backed up by Amazon SageMaker embedding services.

Following these tutorials and your AWS MCP documentation:

- https://aws.amazon.com/blogs/machine-learning/building-enterprise-scale-rag-applications-with-amazon-s3-vectors-and-deepseek-r1-on-amazon-sagemaker-ai/
- https://aws.amazon.com/s3/features/vectors/

Please implement a replacement of the Amazon AgentCore memory based on S3 Vectors and SageMaker in week3day3, week3day4 and week3day5  juniper labs where usage of memory is required. Our goals is change the labs to use S3 Vectors as a persistence layer instead of AgentCore memory due to Account specific issues with the later one. Core business logic should be maintained intact as possible, we just want to replace the persistance layer technology below to able to finish the labs labs/week3day3, labs/week3day4, labes/week3day5.
