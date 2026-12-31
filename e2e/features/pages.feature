Feature: What a person sees and decides

  Scenario: Nothing is written before a person approves the plan
    Given the platform is running with 2 workers and the pipeline "with-plan"
    When the owner adds the label "agent" to an issue
    Then the plan "Add a section with the command." waits in the page Approvals
    And nothing was written to the repository
    When the person rejects the plan with the reason "Use one line"
    Then the plan "Add one line." waits in the page Approvals
    And nothing was written to the repository
    When the person approves the plan
    Then the page of the run shows it as finished
    And the page links to the only pull request of the issue

  Scenario: A person runs a failed task again
    Given the platform is running with 2 workers
    And GitHub refuses to create branches
    When the owner adds the label "agent" to an issue
    Then the task is in the part Failed of the page Queue
    When GitHub works again
    And the person presses "Run again"
    Then the page of the run shows it as finished
    And the change was written by the model only once
    And the page links to the only pull request of the issue

  Scenario: Another worker continues when one is killed
    Given the platform is running with 2 workers
    And the review of the change takes long
    When the owner adds the label "agent" to an issue
    And the worker that has the run is killed during the review
    Then the page of the run shows it as finished
    And the attempts show two different workers
    And the change was written by the model only once
    And the page links to the only pull request of the issue
