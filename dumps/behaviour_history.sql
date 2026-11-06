-- MySQL dump 10.13  Distrib 8.0.46, for Linux (aarch64)
--
-- Host: localhost    Database: NoDam
-- ------------------------------------------------------
-- Server version	8.0.46

/*!40101 SET @OLD_CHARACTER_SET_CLIENT=@@CHARACTER_SET_CLIENT */;
/*!40101 SET @OLD_CHARACTER_SET_RESULTS=@@CHARACTER_SET_RESULTS */;
/*!40101 SET @OLD_COLLATION_CONNECTION=@@COLLATION_CONNECTION */;
/*!50503 SET NAMES utf8mb4 */;
/*!40103 SET @OLD_TIME_ZONE=@@TIME_ZONE */;
/*!40103 SET TIME_ZONE='+00:00' */;
/*!40014 SET @OLD_UNIQUE_CHECKS=@@UNIQUE_CHECKS, UNIQUE_CHECKS=0 */;
/*!40014 SET @OLD_FOREIGN_KEY_CHECKS=@@FOREIGN_KEY_CHECKS, FOREIGN_KEY_CHECKS=0 */;
/*!40101 SET @OLD_SQL_MODE=@@SQL_MODE, SQL_MODE='NO_AUTO_VALUE_ON_ZERO' */;
/*!40111 SET @OLD_SQL_NOTES=@@SQL_NOTES, SQL_NOTES=0 */;

--
-- Table structure for table `behaviour_history`
--

DROP TABLE IF EXISTS `behaviour_history`;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE `behaviour_history` (
  `is_deleted` bit(1) NOT NULL,
  `created_at` datetime(6) DEFAULT NULL,
  `date_plan_id` bigint NOT NULL,
  `id` bigint NOT NULL AUTO_INCREMENT,
  `updated_at` datetime(6) DEFAULT NULL,
  `version` bigint NOT NULL,
  `behaviour` json NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_behaviour_history_date_plan_version` (`date_plan_id`,`version`)
) ENGINE=InnoDB AUTO_INCREMENT=82 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;

--
-- Dumping data for table `behaviour_history`
--

LOCK TABLES `behaviour_history` WRITE;
/*!40000 ALTER TABLE `behaviour_history` DISABLE KEYS */;
INSERT INTO `behaviour_history` VALUES (_binary '\0','2026-08-19 20:38:29.638796',1,1,'2026-08-19 20:38:29.678352',1,'{\"placeId\": 135, \"placePlanId\": 19, \"behaviourType\": \"CHANGE_PLACE\"}'),(_binary '\0','2026-08-19 20:43:51.538721',2,2,'2026-08-19 20:43:51.563655',1,'{\"placeId\": 97, \"behaviourType\": \"ADD_PLACE\", \"nextPlacePlanId\": 22, \"previousPlacePlanId\": 21}'),(_binary '\0','2026-08-19 20:43:51.712543',4,3,'2026-08-19 20:43:51.733002',1,'{\"placePlanId\": 26, \"behaviourType\": \"MOVE_PLACE\", \"nextPlacePlanId\": 25, \"previousPlacePlanId\": 7}'),(_binary '\0','2026-08-19 20:43:51.901884',5,4,'2026-08-19 20:43:51.916227',1,'{\"placePlanId\": 28, \"behaviourType\": \"REMOVE_PLACE\"}'),(_binary '\0','2026-08-19 20:43:51.995464',6,5,'2026-08-19 20:43:52.002786',1,'{\"isFixed\": true, \"placePlanId\": 29, \"behaviourType\": \"FIX_PLACE\"}'),(_binary '\0','2026-08-19 20:43:52.074740',8,6,'2026-08-19 20:43:52.083218',1,'{\"placeId\": 89, \"placePlanId\": 34, \"behaviourType\": \"CHANGE_PLACE\"}'),(_binary '\0','2026-08-19 20:56:11.543976',3,7,'2026-08-19 20:56:11.601835',1,'{\"placeId\": 39, \"behaviourType\": \"ADD_PLACE\", \"nextPlacePlanId\": 24, \"previousPlacePlanId\": 23}'),(_binary '\0','2026-08-19 21:03:28.655383',3,8,'2026-08-19 21:03:28.696010',2,'{\"placeId\": 89, \"placePlanId\": 24, \"behaviourType\": \"CHANGE_PLACE\"}'),(_binary '\0','2026-08-19 21:10:41.153086',7,9,'2026-08-19 21:10:41.541808',1,'{\"placeId\": 97, \"behaviourType\": \"ADD_PLACE\", \"nextPlacePlanId\": null, \"previousPlacePlanId\": 32}'),(_binary '\0','2026-08-19 21:10:41.636415',9,14,'2026-08-19 21:10:41.683120',1,'{\"placePlanId\": 35, \"behaviourType\": \"MOVE_PLACE\", \"nextPlacePlanId\": null, \"previousPlacePlanId\": 36}'),(_binary '\0','2026-08-19 21:10:41.666774',9,17,'2026-08-19 21:10:41.683131',2,'{\"placeId\": 89, \"placePlanId\": 35, \"behaviourType\": \"CHANGE_PLACE\"}'),(_binary '\0','2026-08-19 21:10:41.689134',9,19,'2026-08-19 21:10:41.694772',3,'{\"placePlanId\": 35, \"behaviourType\": \"REMOVE_PLACE\"}'),(_binary '\0','2026-08-19 21:10:41.789797',5,20,'2026-08-19 21:10:41.800176',2,'{\"placeId\": 89, \"placePlanId\": 27, \"behaviourType\": \"CHANGE_PLACE\"}'),(_binary '\0','2026-08-19 21:10:41.792914',8,21,'2026-08-19 21:10:41.806159',2,'{\"placeId\": 97, \"placePlanId\": 34, \"behaviourType\": \"CHANGE_PLACE\"}'),(_binary '\0','2026-08-19 21:10:41.794215',6,22,'2026-08-19 21:10:41.805650',2,'{\"placeId\": 39, \"placePlanId\": 30, \"behaviourType\": \"CHANGE_PLACE\"}'),(_binary '\0','2026-08-19 21:10:41.916873',1,23,'2026-08-19 21:10:41.968772',2,'{\"placePlanId\": 20, \"behaviourType\": \"MOVE_PLACE\", \"nextPlacePlanId\": 19, \"previousPlacePlanId\": 1}'),(_binary '\0','2026-08-19 21:10:41.950892',1,26,'2026-08-19 21:10:41.968795',3,'{\"placeId\": 97, \"placePlanId\": 20, \"behaviourType\": \"CHANGE_PLACE\"}'),(_binary '\0','2026-08-19 21:10:41.973791',1,28,'2026-08-19 21:10:41.977911',4,'{\"placeId\": 124, \"placePlanId\": 19, \"behaviourType\": \"CHANGE_PLACE\"}'),(_binary '\0','2026-08-19 21:14:06.053924',7,29,'2026-08-19 21:14:06.235998',2,'{\"placeId\": 124, \"placePlanId\": 13, \"behaviourType\": \"CHANGE_PLACE\"}'),(_binary '\0','2026-08-19 21:14:06.176857',7,30,'2026-08-19 21:14:06.236008',3,'{\"placeId\": 135, \"placePlanId\": 31, \"behaviourType\": \"CHANGE_PLACE\"}'),(_binary '\0','2026-08-19 21:14:06.203365',7,34,'2026-08-19 21:14:06.236012',4,'{\"placeId\": 39, \"behaviourType\": \"ADD_PLACE\", \"nextPlacePlanId\": 39, \"previousPlacePlanId\": 32}'),(_binary '\0','2026-08-19 21:14:06.224210',7,37,'2026-08-19 21:14:06.236016',5,'{\"placeId\": 97, \"behaviourType\": \"ADD_PLACE\", \"nextPlacePlanId\": 32, \"previousPlacePlanId\": 31}'),(_binary '\0','2026-08-19 21:14:06.241330',7,39,'2026-08-19 21:14:06.244426',6,'{\"placeId\": 89, \"placePlanId\": 14, \"behaviourType\": \"CHANGE_PLACE\"}');
/*!40000 ALTER TABLE `behaviour_history` ENABLE KEYS */;
UNLOCK TABLES;
/*!40103 SET TIME_ZONE=@OLD_TIME_ZONE */;

/*!40101 SET SQL_MODE=@OLD_SQL_MODE */;
/*!40014 SET FOREIGN_KEY_CHECKS=@OLD_FOREIGN_KEY_CHECKS */;
/*!40014 SET UNIQUE_CHECKS=@OLD_UNIQUE_CHECKS */;
/*!40101 SET CHARACTER_SET_CLIENT=@OLD_CHARACTER_SET_CLIENT */;
/*!40101 SET CHARACTER_SET_RESULTS=@OLD_CHARACTER_SET_RESULTS */;
/*!40101 SET COLLATION_CONNECTION=@OLD_COLLATION_CONNECTION */;
/*!40111 SET SQL_NOTES=@OLD_SQL_NOTES */;

-- Dump completed on 2026-08-29  5:07:18
