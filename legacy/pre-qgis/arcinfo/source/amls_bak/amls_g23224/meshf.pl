$count=1;
while(<>){
	s/\s+$//;
	print "$_,$count\n";
	$count++;
}
